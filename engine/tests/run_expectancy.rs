// ABOUTME: Measures the engine's run expectancy by base and out state in league-average games.
// ABOUTME: Prints the site's steal break-even table (cards.RUN_EXPECTANCY) and steal chances per time on first.

//! Runs scored from each base-out state to the end of the half inning, in league-average games
//! where the batting club sends runners from first at the 2024 attempt rate (as tests/hold_runner.rs
//! does). Innings 1 through 8 only, so a walk-off never cuts a half inning short.
//!
//! It also counts, per time a batter reaches first, the stays on first with second open and on
//! second with third open, fewer than two outs: the chances the computer manager draws a steal on
//! (computer_manager.THIRD_STEAL_SHARE).
//!
//! Run with `cargo test --release --test run_expectancy -- --ignored --nocapture`.
//! Seed `20261224`. `GAMES` games.

use baseball_engine::runner::step_plate_appearance;
use baseball_engine::{
    BaseRunners, BattedBallRates, BatterCard, ComputerManager, DefenseRating, FatigueProfile, Game,
    GameFixture, Governance, Half, HitterRates, Park, PitcherCard, PitcherRates, PitcherRole,
    PlateOutcome, Position, PrePaCalls, RunnerRating, Running, Sim, TeamFixture, LEAGUE_BB,
    LEAGUE_H, LEAGUE_HBP, LEAGUE_HR, LEAGUE_K,
};
use rand::rngs::StdRng;
use rand::{Rng, SeedableRng};

const SEED: u64 = 20_261_224;
const GAMES: u64 = 100_000;

/// 2024 MLB: steal attempts per time reaching first, the same rate as tests/hold_runner.rs.
const LEAGUE_ATTEMPT_RATE: f64 = (3617.0 + 961.0) / (25902.0 + 14929.0 + 2020.0);
/// 2024 MLB steal success, 3,617 / (3,617 + 961).
const LEAGUE_SUCCESS: f64 = 3617.0 / (3617.0 + 961.0);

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

/// Index of a base state: first = 1, second = 2, third = 4.
fn base_index(game: &Game) -> usize {
    usize::from(game.bases.first.is_some())
        + 2 * usize::from(game.bases.second.is_some())
        + 4 * usize::from(game.bases.third.is_some())
}

fn batting_runs(game: &Game) -> u32 {
    match game.half {
        Half::Top => game.score.away,
        Half::Bottom => game.score.home,
    }
}

#[test]
#[ignore]
fn print_run_expectancy() {
    let governance = Governance::new();
    // Per state (bases, outs): times seen and runs from there to the end of the half inning.
    let mut seen = [[0u64; 3]; 8];
    let mut runs = [[0u64; 3]; 8];
    let (mut reached, mut at_first, mut at_second) = (0u64, 0u64, 0u64);
    for index in 0..GAMES {
        let seed = SEED + index;
        let mut game = Game::start(fixture(), seed).unwrap();
        let mut sim = Sim::from_seed(seed);
        let mut manager = ComputerManager::from_seed(seed);
        let mut sends = StdRng::seed_from_u64(seed ^ 0x5157_4541);
        let mut drawn_for: Option<String> = None;
        let mut counted_on_second: Option<String> = None;
        // States of the current half inning, with the batting club's runs when each began.
        let mut half: Vec<(usize, usize, u32)> = Vec::new();
        while !game.is_final() {
            let key = (game.inning, game.half);
            if game.inning <= 8 {
                half.push((
                    base_index(&game),
                    usize::from(game.outs),
                    batting_runs(&game),
                ));
            }
            let runner = game.bases.first.clone();
            let open = runner.is_some() && game.bases.second.is_none() && game.outs < 2;
            let lead = game.bases.second.clone();
            if lead.is_some()
                && game.bases.third.is_none()
                && game.outs < 2
                && counted_on_second != lead
            {
                counted_on_second = lead.clone();
                at_second += 1;
            }
            if lead.is_none() {
                counted_on_second = None;
            }
            let mut call = None;
            if open && drawn_for != runner {
                drawn_for = runner.clone();
                at_first += 1;
                if sends.gen::<f64>() < LEAGUE_ATTEMPT_RATE {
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
            let outcome = game.last_result.as_ref().unwrap().outcome;
            if matches!(
                outcome,
                PlateOutcome::Single
                    | PlateOutcome::BuntSingle
                    | PlateOutcome::Walk
                    | PlateOutcome::IntentionalWalk
                    | PlateOutcome::HitByPitch
            ) {
                reached += 1;
            }
            let ended = (game.inning, game.half) != key || game.is_final();
            if ended && key.0 <= 8 {
                let total = match key.1 {
                    Half::Top => game.score.away,
                    Half::Bottom => game.score.home,
                };
                for (bases, outs, at) in half.drain(..) {
                    seen[bases][outs] += 1;
                    runs[bases][outs] += u64::from(total - at);
                }
            }
        }
    }
    let names = ["___", "1__", "_2_", "12_", "__3", "1_3", "_23", "123"];
    println!("bases   0 outs  1 out   2 outs");
    for (bases, name) in names.iter().enumerate() {
        let cells: Vec<String> = (0..3)
            .map(|outs| format!("{:.3}", runs[bases][outs] as f64 / seen[bases][outs] as f64))
            .collect();
        println!("{name}     {}", cells.join("   "));
    }
    println!(
        "per time on first: {:.3} stays on first with second open, {:.3} on second with third open",
        at_first as f64 / reached as f64,
        at_second as f64 / reached as f64
    );
}
