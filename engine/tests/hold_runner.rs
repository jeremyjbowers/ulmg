// ABOUTME: Checks that the fielding club's hold on the runner at first moves steals without moving scoring.
// ABOUTME: League-average games where the batting club sends runners from first at the 2024 attempt rate.

//! The hold is a trade. A tight hold throws out more runners who go and costs the pitcher a
//! little against the batter. Playing behind the runner lets more steals through and takes a
//! few hits away. Each is sized to break even against a runner rated at the 2024 league
//! success rate who goes at the 2024 league attempt rate, so a club that uses one setting all
//! game scores about what it would have scored against the plain hold.
//!
//! Every game is played three times from the same seed, once under each setting. The batting
//! club draws once for each runner's stay on first, with second open and fewer than two outs,
//! the way the site's computer manager does.
//!
//! Seed `20261220`. `HOLD_GAMES` games per setting.

use baseball_engine::runner::step_plate_appearance;
use baseball_engine::{
    BaseRunners, BaserunningEvent, BattedBallRates, BatterCard, ComputerManager, DefenseRating,
    FatigueProfile, Game, GameFixture, Governance, HitterRates, HoldRunner, Park, PitcherCard,
    PitcherRates, PitcherRole, Position, PrePaCalls, RunnerRating, Running, Sim, TeamFixture,
    LEAGUE_BB, LEAGUE_H, LEAGUE_HBP, LEAGUE_HR, LEAGUE_K,
};
use rand::rngs::StdRng;
use rand::{Rng, SeedableRng};

const HOLD_SEED: u64 = 20_261_220;
const HOLD_GAMES: u64 = 20_000;

/// 2024 MLB: steal attempts per time reaching first, (3,617 + 961) / (25,902 + 14,929 + 2,020).
/// The same rate as LEAGUE_STEAL_ATTEMPT_RATE in ulmg/computer_manager.py.
const LEAGUE_ATTEMPT_RATE: f64 = (3617.0 + 961.0) / (25902.0 + 14929.0 + 2020.0);
/// 2024 MLB steal success, 3,617 / (3,617 + 961).
const LEAGUE_SUCCESS: f64 = 3617.0 / (3617.0 + 961.0);

/// Runs per team per game may differ from the plain hold by at most this much. About two
/// standard errors of the paired difference at `HOLD_GAMES` games, and a tenth of what a
/// change a manager would notice looks like.
const RUN_BAND: f64 = 0.03;

const LINEUP_POSITIONS: [Position; 9] = [
    Position::Center,
    Position::Shortstop,
    Position::Dh,
    Position::First,
    Position::Right,
    Position::Left,
    Position::Third,
    Position::Catcher,
    Position::Second,
];

/// The same league-average hitter as tests/distribution.rs.
fn league_hitter() -> HitterRates {
    let single = 0.1425;
    let double = 0.0453;
    let triple = LEAGUE_H - single - double;
    HitterRates {
        k: LEAGUE_K,
        bb: LEAGUE_BB,
        hbp: LEAGUE_HBP,
        single,
        double,
        triple,
        hr: LEAGUE_HR,
        bip_out: 1.0 - (LEAGUE_K + LEAGUE_BB + LEAGUE_HBP + LEAGUE_H + LEAGUE_HR),
    }
}

fn league_pitcher() -> PitcherRates {
    PitcherRates {
        k: LEAGUE_K,
        bb: LEAGUE_BB,
        hbp: LEAGUE_HBP,
        hr: LEAGUE_HR,
        h: LEAGUE_H,
    }
}

fn pitcher_card(id: String, role: PitcherRole) -> PitcherCard {
    PitcherCard {
        id: id.clone(),
        name: id,
        defense: DefenseRating {
            rating: 0.0,
            measured_at: Position::Pitcher,
        },
        rates: league_pitcher(),
        fatigue: FatigueProfile {
            role,
            age: 28,
            start_batters: 22.8,
            relief_batters: 4.1,
        },
        batted_balls: BattedBallRates::default(),
    }
}

fn team(id: &str) -> TeamFixture {
    let lineup = LINEUP_POSITIONS
        .iter()
        .enumerate()
        .map(|(index, position)| BatterCard {
            id: format!("{id}-b{index}"),
            name: format!("{id} {index}"),
            position: *position,
            defense: DefenseRating {
                rating: 0.0,
                measured_at: *position,
            },
            wrc_plus: 100.0,
            rates: league_hitter(),
            batted_balls: BattedBallRates::default(),
        })
        .collect();
    let mut pitchers = vec![pitcher_card(format!("{id}-sp"), PitcherRole::Starter)];
    for index in 0..10 {
        pitchers.push(pitcher_card(
            format!("{id}-rp{index}"),
            PitcherRole::Reliever,
        ));
    }
    TeamFixture {
        id: id.into(),
        name: id.into(),
        home_park_id: "neutral".into(),
        lineup,
        pitchers,
    }
}

fn fixture() -> GameFixture {
    GameFixture {
        postseason: false,
        parks: vec![Park {
            id: "neutral".into(),
            run_factor: 1.0,
            ..Park::default()
        }],
        weather: None,
        away: team("away"),
        home: team("home"),
    }
}

#[derive(Debug, Default)]
struct Tally {
    runs: u64,
    games: u64,
    attempts: u64,
    stolen: u64,
    caught: u64,
    picked_off: u64,
}

impl Tally {
    fn runs_per_team(&self) -> f64 {
        self.runs as f64 / (2 * self.games) as f64
    }

    fn success(&self) -> f64 {
        self.stolen as f64 / self.attempts as f64
    }
}

/// `games` games under `hold`, the batting club sending runners at `attempt_rate`.
fn play(hold: HoldRunner, games: u64, attempt_rate: f64) -> Tally {
    let mut tally = Tally::default();
    let governance = Governance::new();
    for index in 0..games {
        let seed = HOLD_SEED + index;
        let mut game = Game::start(fixture(), seed).unwrap();
        let mut sim = Sim::from_seed(seed);
        let mut manager = ComputerManager::from_seed(seed);
        // The batting club's sends have their own stream, so every setting sees the same sends
        // for as long as the games stay alike.
        let mut sends = StdRng::seed_from_u64(seed ^ 0x5157_4541);
        let mut drawn_for: Option<String> = None;
        let mut guard = 0;
        while !game.is_final() {
            guard += 1;
            assert!(guard < 2_000, "game {index} did not end");
            let runner = game.bases.first.clone();
            let open = runner.is_some() && game.bases.second.is_none() && game.outs < 2;
            let mut call = None;
            if open && drawn_for != runner {
                drawn_for = runner.clone();
                if sends.gen::<f64>() < attempt_rate {
                    call = Some(PrePaCalls {
                        steal: true,
                        ..PrePaCalls::default()
                    });
                }
            }
            if runner.is_none() {
                drawn_for = None;
            }
            let running = Running {
                runners: BaseRunners {
                    first: runner.map(|id| RunnerRating {
                        id,
                        steal_success: Some(LEAGUE_SUCCESS),
                        spd: None,
                    }),
                    ..BaseRunners::default()
                },
                hold_runner: hold,
                ..Running::default()
            };
            step_plate_appearance(
                &mut game,
                &mut sim,
                &mut manager,
                &governance,
                call,
                &running,
            )
            .unwrap();
            if call.is_some() {
                tally.attempts += 1;
                let result = game.last_result.as_ref().unwrap();
                for event in &result.baserunning {
                    match event {
                        BaserunningEvent::StolenBase { .. } => tally.stolen += 1,
                        BaserunningEvent::CaughtStealing { .. } => tally.caught += 1,
                        BaserunningEvent::PickedOff { .. } => tally.picked_off += 1,
                        _ => {}
                    }
                }
            }
        }
        tally.runs += u64::from(game.score.away + game.score.home);
        tally.games += 1;
    }
    tally
}

#[test]
fn each_hold_scores_about_what_the_plain_hold_scores() {
    let hold = play(HoldRunner::Hold, HOLD_GAMES, LEAGUE_ATTEMPT_RATE);
    for setting in [HoldRunner::Tight, HoldRunner::Behind] {
        let other = play(setting, HOLD_GAMES, LEAGUE_ATTEMPT_RATE);
        let gap = other.runs_per_team() - hold.runs_per_team();
        assert!(
            gap.abs() <= RUN_BAND,
            "{setting:?} {:.4} vs hold {:.4} runs per team per game ({gap:+.4}, seed {HOLD_SEED})",
            other.runs_per_team(),
            hold.runs_per_team()
        );
    }
}

#[test]
fn a_tight_hold_cuts_steal_success_and_playing_behind_raises_it() {
    let hold = play(HoldRunner::Hold, HOLD_GAMES / 4, LEAGUE_ATTEMPT_RATE);
    let tight = play(HoldRunner::Tight, HOLD_GAMES / 4, LEAGUE_ATTEMPT_RATE);
    let behind = play(HoldRunner::Behind, HOLD_GAMES / 4, LEAGUE_ATTEMPT_RATE);
    // Every try is a steal or a pickoff. The pickoff comes first and counts against success.
    for tally in [&hold, &tight, &behind] {
        assert_eq!(
            tally.stolen + tally.caught + tally.picked_off,
            tally.attempts
        );
    }
    assert!(
        tight.success() + 0.04 < hold.success() && hold.success() + 0.04 < behind.success(),
        "success tight {:.3} hold {:.3} behind {:.3}",
        tight.success(),
        hold.success(),
        behind.success()
    );
}

/// Sizing the batter cost: prints each setting's runs at several attempt rates. Run with
/// `cargo test --release --test hold_runner -- --ignored --nocapture`.
#[test]
#[ignore]
fn print_the_hold_trade_by_attempt_rate() {
    let games = 100_000;
    for multiple in [0.0, 1.0, 2.0] {
        let rate = LEAGUE_ATTEMPT_RATE * multiple;
        let hold = play(HoldRunner::Hold, games, rate);
        for setting in [HoldRunner::Tight, HoldRunner::Behind] {
            let other = play(setting, games, rate);
            println!(
                "{multiple}x attempts: {setting:?} {:+.4} runs per team per game, success {:.3} vs {:.3}",
                other.runs_per_team() - hold.runs_per_team(),
                other.success(),
                hold.success(),
            );
        }
    }
}
