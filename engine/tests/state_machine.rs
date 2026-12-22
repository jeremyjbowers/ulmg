//! Layer A. Exact state-machine cases. These do not need the simulator.

use baseball_engine::{
    load_json, play_game, service, tired_pitcher_rates, Base, BaserunningEvent, Bases,
    BattedBallRates, CallNote, ComputerManager, Game, GameError, GameFixture, Governance, Half,
    PaResult, PlateOutcome, Position, PrePaCalls, Running, Side, Sim, Status, StealTarget,
};

fn game(postseason: bool) -> Game {
    Game::start(baseball_engine::harness::scripted_fixture(postseason), 1).unwrap()
}

fn two_way_game() -> Game {
    Game::start(baseball_engine::harness::two_way_fixture(false), 1).unwrap()
}

fn dh_index(game: &Game, side: Side) -> usize {
    game.club(side)
        .lineup
        .iter()
        .position(|batter| batter.position == Position::Dh)
        .expect("each club has a designated hitter")
}

#[test]
fn four_outs_are_rejected_and_do_not_change_state() {
    let mut game = game(false);
    game.outs = 2;
    let mut result = baseball_engine::harness::holding_out(&game.bases);
    result.change.outs_added = 2;
    let outs = game.outs;
    let log = game.log.len();
    let score = game.score.clone();
    let err = game.apply_plate_appearance(result).unwrap_err();
    assert_eq!(err, GameError::FourOuts { outs: 2, added: 2 });
    assert_eq!(game.outs, outs);
    assert_eq!(game.log.len(), log);
    assert_eq!(game.score, score);
    assert!(game.last_result.is_none());
}

#[test]
fn the_third_out_is_legal_and_ends_the_half() {
    let mut game = game(false);
    game.outs = 2;
    game.apply_plate_appearance(baseball_engine::harness::holding_out(&game.bases))
        .unwrap();
    assert_eq!(game.outs, 0);
    assert_eq!(game.half, Half::Bottom);
    assert_eq!(game.inning, 1);
    assert_eq!(game.status, Status::InProgress);
}

#[test]
fn a_used_pitcher_cannot_reenter() {
    let mut game = game(false);
    let starter = game.home.pitcher_slot.clone().unwrap();
    let next = game.home.available[0].clone();
    let mut manager = ComputerManager::from_seed(1);
    manager.choose(&mut game, &next).unwrap();
    assert!(game.home.unavailable.contains(&starter));
    assert!(!game.home.in_game.contains(&starter));
    let err = manager.choose(&mut game, &starter).unwrap_err();
    assert_eq!(err, GameError::Reentry { player: starter });
    assert_eq!(game.home.pitcher_slot.as_deref(), Some(next.as_str()));
}

#[test]
fn crossing_the_fatigue_line_finishes_the_plate_appearance_and_leaves_him_in() {
    let mut game = game(false);
    let starter = game.home.pitcher_slot.clone().unwrap();
    {
        let state = game.home.fatigue.get_mut(&starter).unwrap();
        state.effort = 0.0;
        state.ceiling = 3.0;
    }
    let log_before = game.log.len();
    game.apply_plate_appearance(baseball_engine::harness::pitches_only(4))
        .unwrap();
    assert!(game.log.len() > log_before);
    assert!(game.last_result.is_some(), "the plate appearance finished");
    assert_eq!(
        game.home.pitcher_slot.as_deref(),
        Some(starter.as_str()),
        "reaching the line does not take him off the mound"
    );
    assert!(!game.home.unavailable.contains(&starter));
    assert!(
        game.log
            .iter()
            .all(|entry| !entry.text.contains("is pulled")),
        "the line is a warning, not a pull"
    );
    game.apply_plate_appearance(baseball_engine::harness::pitches_only(1))
        .unwrap();
    assert_eq!(game.home.pitcher_slot.as_deref(), Some(starter.as_str()));
}

#[test]
fn a_pitcher_left_in_past_the_fatigue_line_keeps_pitching() {
    let mut game = game(false);
    let starter = game.home.pitcher_slot.clone().unwrap();
    {
        let state = game.home.fatigue.get_mut(&starter).unwrap();
        state.effort = 40.0;
        state.ceiling = 40.0;
    }
    game.apply_plate_appearance(baseball_engine::harness::pitches_only(1))
        .unwrap();
    assert_eq!(game.home.pitcher_slot.as_deref(), Some(starter.as_str()));
    assert!(!game.home.unavailable.contains(&starter));
    assert_eq!(game.home.fatigue[&starter].batters_past_warning, 1);

    ComputerManager::from_seed(3)
        .choose(&mut game, &starter)
        .unwrap();
    assert_eq!(game.home.pitcher_slot.as_deref(), Some(starter.as_str()));
}

#[test]
fn the_state_machine_spends_one_effort_per_batter_faced() {
    let mut ordinary = game(false);
    let pitcher = ordinary.home.pitcher_slot.clone().unwrap();
    ordinary
        .apply_plate_appearance(baseball_engine::harness::pitches_only(4))
        .unwrap();
    let spent = ordinary.home.fatigue[&pitcher].effort;
    assert!(
        (spent - 1.0).abs() < 1e-9,
        "an ordinary batter costs 1 however many pitches he sees, spent {spent}"
    );
    assert_eq!(ordinary.home.fatigue[&pitcher].batters, 1);
    assert_eq!(ordinary.home.fatigue[&pitcher].pitches, 4);

    // His line comes from real outings, which already held good hitters and close games.
    let mut high = game(false);
    high.inning = 9;
    high.outs = 2;
    high.bases = Bases {
        first: Some("r1".into()),
        second: Some("r2".into()),
        third: Some("r3".into()),
    };
    high.away.lineup[0].wrc_plus = 120.0;
    let pitcher = high.home.pitcher_slot.clone().unwrap();
    high.apply_plate_appearance(baseball_engine::harness::pitches_only(2))
        .unwrap();
    let spent = high.home.fatigue[&pitcher].effort;
    assert!(
        (spent - 1.0).abs() < 1e-9,
        "a good hitter with the bases loaded in a tie in the ninth still costs 1, spent {spent}"
    );

    let mut low = game(false);
    low.score.away = 8;
    low.away.lineup[0].wrc_plus = 70.0;
    let pitcher = low.home.pitcher_slot.clone().unwrap();
    low.apply_plate_appearance(baseball_engine::harness::pitches_only(10))
        .unwrap();
    let spent = low.home.fatigue[&pitcher].effort;
    assert!(
        (spent - 1.0).abs() < 1e-9,
        "a weak hitter in a blowout still costs 1, spent {spent}"
    );
}

#[test]
fn a_regulation_game_is_nine_innings_and_pitchers_do_not_hit() {
    let mut game = game(false);
    game.apply_plate_appearance(baseball_engine::harness::solo_home_run())
        .unwrap();
    let mut saw_eighth_in_progress = false;
    let mut guard = 0;
    while !game.is_final() {
        guard += 1;
        assert!(guard < 400, "scripted game did not end");
        if game.inning == 8 {
            saw_eighth_in_progress = true;
        }
        assert!(
            game.inning <= 9,
            "a game that is not tied should not pass the 9th"
        );
        game.apply_plate_appearance(baseball_engine::harness::holding_out(&game.bases))
            .unwrap();
    }
    assert!(saw_eighth_in_progress, "the game ended before the 8th");
    assert_eq!(game.inning, 9);
    assert_eq!(game.status, Status::Final);
    assert_eq!(game.score.away, 1);
    assert_eq!(game.score.home, 0);
    assert_eq!(game.line_score.away.len(), 9);
    assert_eq!(game.line_score.home.len(), 9);

    for side in [Side::Away, Side::Home] {
        let club = game.club(side);
        assert!(club
            .lineup
            .iter()
            .any(|batter| batter.position == Position::Dh));
        for batter in &club.lineup {
            assert_ne!(batter.position, Position::Pitcher);
            assert!(club.pitchers.iter().all(|pitcher| pitcher.id != batter.id));
        }
    }
}

#[test]
fn putting_a_pitcher_in_the_order_is_rejected() {
    let mut game = game(false);
    let pitcher = game.home.pitcher_slot.clone().unwrap();
    let err = game
        .place_in_batting_order(Side::Home, 3, pitcher.clone())
        .unwrap_err();
    assert_eq!(err, GameError::PitcherDoesNotHit { player: pitcher });
    let input = game
        .plate_appearance_input(baseball_engine::PrePaCalls::default())
        .unwrap();
    assert!(game
        .home
        .pitchers
        .iter()
        .chain(&game.away.pitchers)
        .all(|pitcher| pitcher.id != input.hitter_id));
}

#[test]
fn a_two_way_starter_hits_as_the_designated_hitter_and_pitches() {
    let mut game = two_way_game();
    let home = game.home.pitcher_slot.clone().unwrap();
    let away = game.away.pitcher_slot.clone().unwrap();
    assert_eq!(game.home.lineup[dh_index(&game, Side::Home)].id, home);
    assert_eq!(game.away.lineup[dh_index(&game, Side::Away)].id, away);
    assert_eq!(
        game.home.in_game.iter().filter(|id| *id == &home).count(),
        1
    );

    game.apply_plate_appearance(baseball_engine::harness::holding_out(&game.bases))
        .unwrap();
    assert_eq!(game.home.fatigue[&home].pitches, 1);

    game.apply_plate_appearance(baseball_engine::harness::holding_out(&game.bases))
        .unwrap();
    assert_eq!(game.away.batter_index, dh_index(&game, Side::Away));
    assert_eq!(game.away.lineup[game.away.batter_index].id, away);
    game.apply_plate_appearance(baseball_engine::harness::holding_out(&game.bases))
        .unwrap();
}

#[test]
fn a_pitcher_who_is_not_the_designated_hitter_still_cannot_bat() {
    let mut fixture = baseball_engine::harness::scripted_fixture(false);
    let pitcher = fixture.home.pitchers[0].id.clone();
    fixture.home.lineup[0].id = pitcher.clone();
    let err = Game::start(fixture, 1).unwrap_err();
    assert!(
        matches!(err, GameError::InvalidFixture(ref msg) if msg.contains(&pitcher)),
        "{err}"
    );
}

#[test]
fn a_two_way_pitcher_stays_in_the_order_when_he_leaves_the_mound() {
    let mut game = two_way_game();
    let two_way = game.home.pitcher_slot.clone().unwrap();
    {
        let state = game.home.fatigue.get_mut(&two_way).unwrap();
        state.effort = 0.0;
        state.ceiling = 3.0;
    }
    game.apply_plate_appearance(baseball_engine::harness::pitches_only(4))
        .unwrap();
    assert_eq!(
        game.home.pitcher_slot.as_deref(),
        Some(two_way.as_str()),
        "the fatigue line does not pull him"
    );
    let next = game.home.available[0].clone();
    let mut manager = ComputerManager::from_seed(2);
    manager.choose(&mut game, &next).unwrap();
    assert_eq!(game.home.lineup[dh_index(&game, Side::Home)].id, two_way);
    assert!(game.home.in_game.contains(&two_way));
    assert!(!game.home.unavailable.contains(&two_way));

    let err = manager.choose(&mut game, &two_way).unwrap_err();
    assert_eq!(
        err,
        GameError::Reentry {
            player: two_way.clone()
        }
    );
    assert_ne!(game.home.pitcher_slot.as_deref(), Some(two_way.as_str()));
}

#[test]
fn regular_season_extras_put_the_previous_batter_on_second() {
    let mut game = game(false);
    for _ in 0..54 {
        assert_eq!(game.status, Status::InProgress);
        game.apply_plate_appearance(baseball_engine::harness::holding_out(&game.bases))
            .unwrap();
    }
    assert_eq!(game.status, Status::InProgress);
    assert_eq!(game.inning, 10);
    assert_eq!(game.half, Half::Top);
    assert_eq!(game.outs, 0);
    assert_eq!(game.away.batter_index, 0);
    let ghost = (game.away.batter_index + 8) % 9;
    assert_eq!(ghost, 8);
    assert_eq!(
        game.bases.second.as_deref(),
        Some(game.away.lineup[ghost].id.as_str())
    );
    assert!(game.bases.first.is_none());
    assert!(game.bases.third.is_none());
}

#[test]
fn postseason_extras_leave_second_empty() {
    let mut game = game(true);
    assert!(game.postseason);
    for _ in 0..54 {
        assert_eq!(game.status, Status::InProgress);
        game.apply_plate_appearance(baseball_engine::harness::holding_out(&game.bases))
            .unwrap();
    }
    assert_eq!(game.inning, 10);
    assert_eq!(game.half, Half::Top);
    assert_eq!(game.status, Status::InProgress);
    assert!(game.bases.first.is_none());
    assert!(game.bases.second.is_none());
    assert!(game.bases.third.is_none());
}

#[test]
fn three_buckets_start_with_the_lineup_in_and_the_bullpen_available() {
    let game = game(false);
    for side in [Side::Away, Side::Home] {
        let club = game.club(side);
        assert_eq!(club.in_game.len(), 10);
        assert_eq!(club.available.len(), 1);
        assert!(club.unavailable.is_empty());
        assert!(club.pitcher_slot.is_some());
    }
}

#[test]
fn defense_is_the_sum_of_the_fielders_and_the_pitcher() {
    let mut game = game(false);
    for batter in &mut game.home.lineup {
        batter.defense.rating = match batter.position {
            Position::Dh => 50.0,
            Position::Catcher => 4.0,
            _ => 1.0,
        };
    }
    let pitcher = game.home.pitcher_slot.clone().unwrap();
    game.home
        .pitchers
        .iter_mut()
        .find(|card| card.id == pitcher)
        .unwrap()
        .defense
        .rating = 2.0;
    assert!((game.defense_rating(Side::Home) - 13.0).abs() < 1e-9);
    let input = game
        .plate_appearance_input(baseball_engine::PrePaCalls::default())
        .unwrap();
    assert!((input.defense - 13.0).abs() < 1e-9);
}

#[test]
fn returned_state_is_what_the_next_plate_appearance_reads() {
    let mut game = game(false);
    game.apply_plate_appearance(baseball_engine::harness::holding_out(&game.bases))
        .unwrap();
    let saved = serde_json::to_string(&game).unwrap();
    let loaded: Game = serde_json::from_str(&saved).unwrap();
    assert_eq!(loaded, game, "the state did not survive a JSON round trip");
    assert_eq!(loaded.outs, 1);
    assert_eq!(loaded.log.len(), game.log.len());
    assert_eq!(loaded.results.len(), 1);
    assert!(loaded.last_result.is_some());
}

#[test]
fn governance_does_not_redraw() {
    let governance = Governance::new();
    let result = baseball_engine::harness::holding_out(&Bases::empty());
    let reviewed = governance.review(result.clone());
    assert_eq!(reviewed.outcome, result.outcome);
    assert_eq!(reviewed.change, result.change);
    assert_eq!(governance.redraws, 0);
}

#[test]
fn the_fixture_plays_one_regular_season_game() {
    let path = format!("{}/fixtures/game.json", env!("CARGO_MANIFEST_DIR"));
    let fixture: GameFixture = load_json(&path).unwrap();
    assert!(!fixture.postseason);
    assert!(fixture.parks.iter().any(|park| park.run_factor == 1.0));
    for team in [&fixture.away, &fixture.home] {
        assert_eq!(team.lineup.len(), 9);
        assert!(fixture
            .parks
            .iter()
            .any(|park| park.id == team.home_park_id));
        assert!(team
            .lineup
            .iter()
            .any(|batter| batter.position == Position::Dh));
        for batter in &team.lineup {
            assert!((batter.rates.sum() - 1.0).abs() < 1e-6, "{}", batter.id);
            assert!(team.pitchers.iter().all(|pitcher| pitcher.id != batter.id));
            assert_ne!(batter.position, Position::Pitcher);
        }
    }
    let home_park = fixture
        .parks
        .iter()
        .find(|park| park.id == fixture.home.home_park_id)
        .unwrap();
    assert!((home_park.run_factor - 1.0).abs() < 1e-12);

    let mut game = Game::start(fixture, 42).unwrap();
    let mut sim = Sim::from_seed(42);
    let mut manager = ComputerManager::from_seed(99);
    let governance = Governance::new();
    play_game(&mut game, &mut sim, &mut manager, &governance).unwrap();
    assert_eq!(game.status, Status::Final);
    assert!(
        game.inning >= 9 && game.inning < 30,
        "inning {}",
        game.inning
    );
    assert_eq!(governance.redraws, 0);
    let saved: Game = serde_json::from_str(&serde_json::to_string(&game).unwrap()).unwrap();
    assert_eq!(
        saved, game,
        "the final state did not survive a JSON round trip"
    );
    for result in &game.results {
        if !result.batter_completed {
            continue;
        }
        assert!(game
            .away
            .pitchers
            .iter()
            .chain(&game.home.pitchers)
            .all(|pitcher| pitcher.id != result.batter_id));
    }
}

#[test]
fn the_log_names_the_double_play_and_the_sacrifice_fly() {
    let mut game = game(false);
    let mut double_play = baseball_engine::harness::holding_out(&Bases::empty());
    double_play.outcome = PlateOutcome::GroundedIntoDoublePlay;
    double_play.change.outs_added = 2;
    game.apply_plate_appearance(double_play).unwrap();
    assert_eq!(game.outs, 2);
    assert!(game
        .log
        .last()
        .unwrap()
        .text
        .contains("grounded into a double play"));

    let mut sacrifice = baseball_engine::harness::holding_out(&Bases::empty());
    sacrifice.outcome = PlateOutcome::SacrificeFly;
    sacrifice.change.runs_scored = 1;
    game.outs = 0;
    game.apply_plate_appearance(sacrifice).unwrap();
    assert_eq!(game.score.away, 1);
    let logged = game
        .log
        .iter()
        .rev()
        .find(|entry| entry.text.contains("sacrifice fly"))
        .expect("the sacrifice fly is logged");
    assert_eq!(logged.half, Half::Top);
}

#[test]
fn a_sacrifice_fly_is_a_plate_appearance_and_not_an_at_bat() {
    assert!(!PlateOutcome::SacrificeFly.is_at_bat());
    assert!(PlateOutcome::GroundedIntoDoublePlay.is_at_bat());
    assert!(PlateOutcome::GroundOut.is_at_bat());
    assert!(PlateOutcome::FlyOut.is_at_bat());
    assert!(PlateOutcome::LineOut.is_at_bat());
}

#[test]
fn batted_ball_rates_that_do_not_sum_to_one_are_rejected() {
    let mut fixture = baseball_engine::harness::scripted_fixture(false);
    fixture.away.lineup[0].batted_balls = BattedBallRates {
        gb: 0.5,
        fb: 0.5,
        ld: 0.5,
    };
    let err = Game::start(fixture, 1).unwrap_err();
    assert!(matches!(err, GameError::InvalidFixture(msg) if msg.contains("batted-ball")));

    let mut fixture = baseball_engine::harness::scripted_fixture(false);
    fixture.home.pitchers[0].batted_balls.gb = -0.1;
    assert!(Game::start(fixture, 1).is_err());
}

#[test]
fn a_park_event_factor_of_zero_is_refused() {
    let mut fixture = baseball_engine::harness::scripted_fixture(false);
    fixture.parks[0].hr_factor = Some(0.0);
    let err = Game::start(fixture, 1).unwrap_err();
    assert!(matches!(err, GameError::InvalidFixture(msg) if msg.contains("home run")));
}

fn play_line(result: PaResult) -> String {
    let mut game = game(false);
    game.apply_plate_appearance(result).unwrap();
    game.log.last().unwrap().text.clone()
}

#[test]
fn a_plate_appearance_without_a_call_does_not_mention_one() {
    let text = play_line(baseball_engine::harness::pitches_only(4));
    assert!(text.contains("walked"), "{text}");
    assert!(!text.contains("Hit-and-run"), "{text}");
    assert!(!text.contains("stole"), "{text}");
    assert!(!text.contains("Steal not attempted"), "{text}");
}

#[test]
fn a_plate_appearance_log_line_does_not_count_pitches() {
    let text = play_line(baseball_engine::harness::pitches_only(4));
    assert!(text.contains("walked"), "{text}");
    assert!(!text.contains(" pitch."), "{text}");
    assert!(!text.contains(" pitches."), "{text}");
}

#[test]
fn a_stolen_base_is_named_before_the_batter() {
    let game = game(false);
    let runner = game.away.lineup[8].clone();
    let batter = game.away.lineup[game.away.batter_index].clone();
    let mut result = baseball_engine::harness::pitches_only(1);
    result.batter_id = batter.id.clone();
    result.baserunning = vec![BaserunningEvent::StolenBase {
        runner: runner.id.clone(),
        to: Base::Second,
    }];
    let text = play_line(result);
    let stole = text.find("stole second").expect(&text);
    let walked = text.find("walked").expect(&text);
    assert!(
        text.contains(&format!("{} stole second.", runner.name)),
        "{text}"
    );
    assert!(text.contains(&format!("{} walked.", batter.name)), "{text}");
    assert!(stole < walked, "{text}");
}

#[test]
fn a_caught_stealing_that_ends_the_plate_appearance_names_the_runner() {
    let mut game = game(false);
    game.outs = 2;
    let runner = game.away.lineup[8].clone();
    let batter = game.away.lineup[game.away.batter_index].clone();
    let mut result = baseball_engine::harness::pitches_only(1);
    result.batter_id = batter.id.clone();
    result.outcome = PlateOutcome::CaughtStealing;
    result.batter_completed = false;
    result.change.outs_added = 1;
    result.baserunning = vec![BaserunningEvent::CaughtStealing {
        runner: runner.id.clone(),
        at: Base::Second,
    }];
    game.apply_plate_appearance(result).unwrap();
    let text = game.log.last().unwrap().text.clone();
    assert!(
        text.contains(&format!("{} was caught stealing.", runner.name)),
        "{text}"
    );
    assert!(
        !text.contains(&format!("{} was caught stealing", batter.name)),
        "{text}"
    );
}

#[test]
fn a_steal_that_was_not_tried_says_the_runner_held() {
    let mut result = baseball_engine::harness::pitches_only(3);
    result.outcome = PlateOutcome::Strikeout;
    result.call_note = Some(CallNote::StealHeld);
    let text = play_line(result);
    let held = text.find("Steal not attempted (held).").expect(&text);
    let struck = text.find("struck out").expect(&text);
    assert!(held < struck, "{text}");
}

#[test]
fn a_hit_and_run_is_named_after_the_batter() {
    let mut result = baseball_engine::harness::pitches_only(2);
    result.outcome = PlateOutcome::Single;
    result.call_note = Some(CallNote::HitAndRunSucceeded);
    let text = play_line(result.clone());
    let singled = text.find("singled").expect(&text);
    let succeeded = text.find("Hit-and-run succeeded.").expect(&text);
    assert!(singled < succeeded, "{text}");

    result.outcome = PlateOutcome::Strikeout;
    result.call_note = Some(CallNote::HitAndRunFailed);
    let text = play_line(result.clone());
    assert!(text.contains("struck out."), "{text}");
    assert!(text.contains("Hit-and-run failed."), "{text}");

    result.outcome = PlateOutcome::GroundOut;
    result.call_note = Some(CallNote::HitAndRun);
    let text = play_line(result.clone());
    assert!(text.contains("grounded out. Hit-and-run."), "{text}");

    result.outcome = PlateOutcome::Walk;
    result.call_note = Some(CallNote::HitAndRunNoRunner);
    let text = play_line(result);
    let skipped = text
        .find("Hit-and-run not attempted (no runner on first).")
        .expect(&text);
    let walked = text.find("walked").expect(&text);
    assert!(skipped < walked, "{text}");
}

fn two_hundred() -> baseball_engine::HitterRates {
    baseball_engine::HitterRates {
        k: 0.20,
        bb: 0.0,
        hbp: 0.0,
        single: 0.20,
        double: 0.0,
        triple: 0.0,
        hr: 0.0,
        bip_out: 0.60,
    }
}

fn spend(game: &mut Game, side: Side) {
    let id = game.club(side).pitcher_slot.clone().unwrap();
    let state = game.club_mut(side).fatigue.get_mut(&id).unwrap();
    state.effort = state.ceiling;
}

#[test]
fn a_held_steal_does_not_count_as_a_batter_past_the_line() {
    let mut game = game(false);
    for batter in &mut game.away.lineup {
        batter.rates = two_hundred();
    }
    let starter = game.home.pitcher_slot.clone().unwrap();
    spend(&mut game, Side::Home);
    let mut held = baseball_engine::harness::pitches_only(0);
    held.outcome = PlateOutcome::HeldSteal;
    held.batter_completed = false;
    held.pitches.clear();
    held.held_for_second_steal = true;
    game.apply_plate_appearance(held).unwrap();
    assert_eq!(game.home.fatigue[&starter].batters_past_warning, 0);
    assert_eq!(
        game.home.fatigue[&starter].effort,
        game.home.fatigue[&starter].ceiling
    );
    let next = game
        .plate_appearance_input(baseball_engine::PrePaCalls::default())
        .unwrap();
    assert_eq!(game.home.fatigue[&starter].batters, 0);
    assert_eq!(
        next.pitcher,
        tired_pitcher_rates(&game.home.pitchers[0].rates, 0),
        "the at-bat after a stolen second is still the first batter past the line"
    );
}

#[test]
fn a_caught_stealing_or_pickoff_does_not_count_as_a_batter_past_the_line() {
    for (outcome, outs_before) in [
        (PlateOutcome::HeldSteal, 0),
        (PlateOutcome::CaughtStealing, 0),
        (PlateOutcome::PickedOff, 0),
        (PlateOutcome::CaughtStealing, 2),
    ] {
        let mut game = game(false);
        for batter in &mut game.away.lineup {
            batter.rates = two_hundred();
        }
        game.outs = outs_before;
        let starter = game.home.pitcher_slot.clone().unwrap();
        spend(&mut game, Side::Home);
        let mut play = baseball_engine::harness::pitches_only(4);
        play.outcome = outcome;
        play.batter_completed = false;
        play.pitches.clear();
        play.baserunning_only = true;
        play.change.outs_added = if outcome == PlateOutcome::HeldSteal {
            0
        } else {
            1
        };
        game.apply_plate_appearance(play).unwrap();
        assert_eq!(
            game.home.fatigue[&starter].batters_past_warning, 0,
            "{outcome:?} with {outs_before} outs is not a batter"
        );
        assert_eq!(
            game.home.fatigue[&starter].effort,
            game.home.fatigue[&starter].ceiling
        );
        if outs_before + play_outs(outcome) < 3 {
            let next = game
                .plate_appearance_input(baseball_engine::PrePaCalls::default())
                .unwrap();
            assert_eq!(
                next.pitcher,
                tired_pitcher_rates(&game.home.pitchers[0].rates, 0),
                "{outcome:?} leaves the next plate appearance as the first past the line"
            );
        }
    }
}

fn play_outs(outcome: PlateOutcome) -> u8 {
    if outcome == PlateOutcome::HeldSteal {
        0
    } else {
        1
    }
}

#[test]
fn a_pitcher_left_in_past_the_line_wears_down_by_batter_and_stays() {
    let mut game = game(false);
    let reliever = game.home.available[0].clone();
    game.home.available.clear();
    for batter in &mut game.away.lineup {
        batter.rates = two_hundred();
    }
    let starter = game.home.pitcher_slot.clone().unwrap();
    let fresh = game.home.pitchers[0].rates.clone();
    let before = game
        .plate_appearance_input(baseball_engine::PrePaCalls::default())
        .unwrap();
    assert_eq!(
        before.pitcher, fresh,
        "before the line his card is his card"
    );
    spend(&mut game, Side::Home);

    let first = game
        .plate_appearance_input(baseball_engine::PrePaCalls::default())
        .unwrap();
    assert_eq!(first.rates, two_hundred(), "the hitter's card is untouched");
    assert_eq!(first.pitcher, tired_pitcher_rates(&fresh, 0));
    assert!(
        first.pitcher.h > fresh.h && first.pitcher.bb > fresh.bb && first.pitcher.hr > fresh.hr
    );
    assert!(
        first.pitcher.k < fresh.k,
        "a tired arm strikes out fewer, not more"
    );

    game.apply_plate_appearance(baseball_engine::harness::pitches_only(1))
        .unwrap();
    assert_eq!(game.home.pitcher_slot.as_deref(), Some(starter.as_str()));
    assert!(
        !game.home.unavailable.contains(&starter),
        "staying past the line does not take him out of the game"
    );
    assert_eq!(game.home.fatigue[&starter].batters_past_warning, 1);

    let second = game
        .plate_appearance_input(baseball_engine::PrePaCalls::default())
        .unwrap();
    assert_eq!(second.pitcher, tired_pitcher_rates(&fresh, 1));
    assert!(
        second.pitcher.h > first.pitcher.h,
        "each batter past the line is worse"
    );
    assert!(second.pitcher.k < first.pitcher.k);

    game.home.available.push(reliever.clone());
    ComputerManager::from_seed(4)
        .choose(&mut game, &reliever)
        .unwrap();
    let relief_card = game
        .home
        .pitchers
        .iter()
        .find(|card| card.id == reliever)
        .unwrap()
        .rates
        .clone();
    let cleared = game
        .plate_appearance_input(baseball_engine::PrePaCalls::default())
        .unwrap();
    assert_eq!(cleared.pitcher, relief_card, "a new pitcher starts fresh");
    assert_eq!(game.home.fatigue[&reliever].batters_past_warning, 0);

    spend(&mut game, Side::Home);
    let relief = game
        .plate_appearance_input(baseball_engine::PrePaCalls::default())
        .unwrap();
    assert_eq!(
        relief.pitcher,
        tired_pitcher_rates(&relief_card, 0),
        "a reliever past his own line starts the same ramp"
    );
    assert_eq!(game.home.pitcher_slot.as_deref(), Some(reliever.as_str()));
    assert!(!game.home.unavailable.contains(&reliever));
}

#[test]
fn the_computer_still_pulls_a_spent_pitcher_when_someone_can_pitch() {
    let mut game = game(false);
    let starter = game.home.pitcher_slot.clone().unwrap();
    let reliever = game.home.available[0].clone();
    spend(&mut game, Side::Home);
    let mut manager = ComputerManager::from_seed(5);
    let mut sim = Sim::from_seed(5);
    baseball_engine::runner::step_plate_appearance(
        &mut game,
        &mut sim,
        &mut manager,
        &Governance::new(),
        None,
        &baseball_engine::Running::default(),
    )
    .unwrap();
    assert_eq!(game.home.pitcher_slot.as_deref(), Some(reliever.as_str()));
    assert_ne!(game.home.pitcher_slot.as_deref(), Some(starter.as_str()));
}

fn bottom_of_the_ninth() -> Game {
    let mut game = game(false);
    game.half = Half::Bottom;
    game.inning = 9;
    game.outs = 0;
    game.score.away = 0;
    game.score.home = 0;
    game.bases = Bases::empty();
    game.bases.third = Some(game.home.lineup[8].id.clone());
    game
}

#[test]
fn a_steal_of_home_scores_before_the_batter_and_can_walk_off() {
    let start = bottom_of_the_ninth();
    let runner = start.bases.third.clone().unwrap();
    let batter_index = start.home.batter_index;
    let pitcher = start.away.pitcher_slot.clone().unwrap();
    let mut calls = PrePaCalls::default();
    calls.steal = true;
    let running = Running {
        steal_targets: vec![StealTarget::Home],
        ..Running::default()
    };
    let mut safe = false;
    let mut out = false;
    for seed in 0..80 {
        let stepped = service::step(start.clone(), Some(calls), seed, &running).unwrap();
        let result = &stepped.result;
        assert!(
            result.baserunning.iter().any(|event| match event {
                BaserunningEvent::StolenBase { runner: id, .. }
                | BaserunningEvent::CaughtStealing { runner: id, .. }
                | BaserunningEvent::PickedOff { runner: id, .. }
                | BaserunningEvent::Scored { runner: id } => id == &runner,
                _ => false,
            }),
            "{result:?}"
        );
        assert!(result.baserunning_only, "{result:?}");
        assert!(!result.batter_completed);
        assert!(result.pitches.is_empty());
        assert!(!result.held_for_second_steal);
        assert_eq!(stepped.state.home.batter_index, batter_index);
        assert_eq!(stepped.state.away.fatigue[&pitcher].batters, 0);
        if result.change.runs_scored == 1 {
            assert_eq!(stepped.state.score.home, 1);
            assert_eq!(stepped.state.status, Status::Final);
            let stole = stepped
                .state
                .log
                .iter()
                .find(|entry| entry.text.contains("stole home"))
                .unwrap_or_else(|| panic!("{:?}", stepped.state.log));
            assert!(stole.text.contains("0-0"), "{}", stole.text);
            assert!(!stole.text.contains("pitch"), "{}", stole.text);
            assert!(stepped
                .state
                .log
                .iter()
                .any(|entry| entry.text.contains("Walk-off")));
            safe = true;
        } else {
            assert_eq!(stepped.state.score.home, 0);
            assert_eq!(stepped.state.status, Status::InProgress);
            assert_eq!(result.change.outs_added, 1);
            out = true;
        }
    }
    assert!(
        safe,
        "a steal of home in a tie bottom of the ninth should walk off"
    );
    assert!(out, "a failed steal of home should leave the game going");
}
