//! Pitcher fatigue, counted in batters faced. The state machine spends effort. The sim only receives the current total.
//!
//! The card carries batters per start and per relief appearance. A weak hitter is under 85 wRC+.

use rand::Rng;

use crate::model::{FatigueProfile, PitcherRates};

/// Batters added to a starter's line on top of his real batters per start.
/// ULMG managers come from Strat-O-Matic workloads, so starters get a little more rope than MLB gives them.
pub const START_GRACE_BATTERS: f64 = 3.0;
/// 2026 MLB medians: batters per start among pitchers who only started, and per relief appearance
/// among those who only relieved. A profile with no number of its own uses these.
pub const LEAGUE_START_BATTERS: f64 = 22.8;
pub const LEAGUE_RELIEF_BATTERS: f64 = 4.1;
/// Through age 30 the line is drawn within this share of itself, either way.
pub const YOUNG_DRAW_SHARE: f64 = 0.08;
/// The narrowest young window, in batters, so a one-inning reliever still varies.
pub const YOUNG_DRAW_MIN_BATTERS: f64 = 1.0;
pub const OLD_DOWNSIDE: f64 = 0.14;
pub const OLD_UPSIDE: f64 = 0.04;
pub const WEAK_HITTER_WRC: f64 = 85.0;
pub const GOOD_HITTER_WRC: f64 = 115.0;
/// Past the line, each batter multiplies his odds of allowing a walk, a hit or a home run by this much more,
/// and divides his strikeout odds by the same factor.
pub const TIRED_ODDS_STEP: f64 = 0.12;
/// The most that factor reaches.
pub const TIRED_ODDS_CAP: f64 = 2.0;

/// The line before the draw: his batters per start plus the grace when he started the game, his batters per relief appearance otherwise.
pub fn base_ceiling(profile: &FatigueProfile, starting: bool) -> f64 {
    let own = |batters: f64, league: f64| if batters > 0.0 { batters } else { league };
    if starting {
        own(profile.start_batters, LEAGUE_START_BATTERS) + START_GRACE_BATTERS
    } else {
        own(profile.relief_batters, LEAGUE_RELIEF_BATTERS)
    }
}

/// Inclusive window around the base ceiling, in batters.
///
/// Age 30 and under is 8 percent either way, never under one batter. Age 38 and over is −14% to +4%.
/// Ages 31 through 37 sit on a straight line between those windows.
pub fn draw_window(age: u8, ceiling: f64) -> (f64, f64) {
    let young = (ceiling * YOUNG_DRAW_SHARE).max(YOUNG_DRAW_MIN_BATTERS);
    if age <= 30 {
        return (ceiling - young, ceiling + young);
    }
    let old_down = ceiling * OLD_DOWNSIDE;
    let old_up = ceiling * OLD_UPSIDE;
    let t = ((age - 30) as f64 / 8.0).clamp(0.0, 1.0);
    let down = young + t * (old_down - young);
    let up = young + t * (old_up - young);
    (ceiling - down, ceiling + up)
}

pub fn draw_ceiling(profile: &FatigueProfile, starting: bool, rng: &mut impl Rng) -> f64 {
    let (low, high) = draw_window(profile.age, base_ceiling(profile, starting));
    if high <= low {
        return low.max(1.0);
    }
    rng.gen_range(low..=high).max(1.0)
}

/// Effort charged for one batter faced. Low leverage against a weak hitter replaces the tier.
pub fn effort_per_batter(leverage: f64, wrc_plus: f64) -> f64 {
    if leverage <= 0.7 && wrc_plus < WEAK_HITTER_WRC {
        return 0.90;
    }
    let mut cost = if leverage >= 2.0 {
        1.30
    } else if leverage >= 1.5 {
        1.15
    } else {
        1.0
    };
    if wrc_plus >= GOOD_HITTER_WRC {
        cost += 0.10;
    }
    cost
}

/// How much easier he is to hit for the next batter. `batters_past` counts the plate appearances
/// already started past the line, so the first batter past it is 1.12 and the factor stops at 2.
pub fn tired_odds_factor(batters_past: u32) -> f64 {
    (1.0 + TIRED_ODDS_STEP * f64::from(batters_past.saturating_add(1))).min(TIRED_ODDS_CAP)
}

/// His card for the next batter once he is past the line. Walks, home runs and hits get likelier
/// in odds, strikeouts less likely, and hit-by-pitch stays. The matchup then runs as usual,
/// so a good hitter gains more from a tired arm than a weak one.
pub fn tired_pitcher_rates(rates: &PitcherRates, batters_past: u32) -> PitcherRates {
    let factor = tired_odds_factor(batters_past);
    PitcherRates {
        k: scale_odds(rates.k, 1.0 / factor),
        bb: scale_odds(rates.bb, factor),
        hbp: rates.hbp,
        hr: scale_odds(rates.hr, factor),
        h: scale_odds(rates.h, factor),
    }
}

fn scale_odds(rate: f64, factor: f64) -> f64 {
    if rate <= 0.0 || rate >= 1.0 {
        return rate;
    }
    let odds = rate / (1.0 - rate) * factor;
    odds / (1.0 + odds)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::PitcherRole;

    fn profile(age: u8, start: f64, relief: f64) -> FatigueProfile {
        FatigueProfile {
            role: PitcherRole::Starter,
            age,
            start_batters: start,
            relief_batters: relief,
        }
    }

    #[test]
    fn a_starter_gets_his_batters_per_start_plus_the_grace() {
        let line = base_ceiling(&profile(28, 22.1, 4.0), true);
        assert!((line - 25.1).abs() < 1e-9);
    }

    #[test]
    fn a_pitcher_who_enters_in_relief_gets_his_relief_line_and_no_grace() {
        let line = base_ceiling(&profile(28, 22.1, 4.0), false);
        assert!((line - 4.0).abs() < 1e-9);
    }

    #[test]
    fn a_profile_without_batters_draws_the_league_line() {
        let empty = profile(28, 0.0, 0.0);
        assert!(
            (base_ceiling(&empty, true) - (LEAGUE_START_BATTERS + START_GRACE_BATTERS)).abs()
                < 1e-9
        );
        assert!((base_ceiling(&empty, false) - LEAGUE_RELIEF_BATTERS).abs() < 1e-9);
        let old: FatigueProfile = serde_json::from_str(
            r#"{"role": "starter", "age": 30, "season_pitches_per_appearance": 95.0}"#,
        )
        .unwrap();
        assert_eq!(old.start_batters, 0.0);
    }

    #[test]
    fn draw_windows_hit_the_stated_ends() {
        let (low, high) = draw_window(28, 25.0);
        assert!((low - 23.0).abs() < 1e-9);
        assert!((high - 27.0).abs() < 1e-9);

        // Eight percent of 4 is under a batter, so the window is one batter either way.
        let (low, high) = draw_window(28, 4.0);
        assert!((low - 3.0).abs() < 1e-9);
        assert!((high - 5.0).abs() < 1e-9);

        let (low, high) = draw_window(38, 25.0);
        assert!((low - 21.5).abs() < 1e-9);
        assert!((high - 26.0).abs() < 1e-9);

        let (low, high) = draw_window(40, 25.0);
        assert!((low - 21.5).abs() < 1e-9);
        assert!((high - 26.0).abs() < 1e-9);
    }

    #[test]
    fn draws_stay_inside_the_window() {
        use rand::SeedableRng;
        let mut rng = rand::rngs::StdRng::seed_from_u64(20261216);
        let card = profile(28, 22.0, 4.0);
        for _ in 0..500 {
            let start = draw_ceiling(&card, true, &mut rng);
            assert!((23.0..=27.0).contains(&start), "start line {start}");
            let relief = draw_ceiling(&card, false, &mut rng);
            assert!((3.0..=5.0).contains(&relief), "relief line {relief}");
        }
    }

    #[test]
    fn effort_table() {
        assert!((effort_per_batter(1.0, 100.0) - 1.0).abs() < 1e-12);
        assert!((effort_per_batter(1.5, 100.0) - 1.15).abs() < 1e-12);
        assert!((effort_per_batter(2.0, 100.0) - 1.30).abs() < 1e-12);
        assert!((effort_per_batter(1.0, 115.0) - 1.10).abs() < 1e-12);
        assert!((effort_per_batter(2.0, 120.0) - 1.40).abs() < 1e-12);
        assert!((effort_per_batter(0.7, 84.9) - 0.90).abs() < 1e-12);
        // 85 is not under the weak line, so the discount does not apply.
        assert!((effort_per_batter(0.5, 85.0) - 1.0).abs() < 1e-12);
        assert!((effort_per_batter(0.69, 70.0) - 0.90).abs() < 1e-12);
    }

    #[test]
    fn the_tired_factor_ramps_by_batter_and_stops_at_two() {
        assert!((tired_odds_factor(0) - 1.12).abs() < 1e-12);
        assert!((tired_odds_factor(1) - 1.24).abs() < 1e-12);
        assert!((tired_odds_factor(3) - 1.48).abs() < 1e-12);
        assert!((tired_odds_factor(7) - 1.96).abs() < 1e-12);
        assert!((tired_odds_factor(8) - 2.0).abs() < 1e-12);
        assert!((tired_odds_factor(50) - 2.0).abs() < 1e-12);
    }

    #[test]
    fn a_tired_pitcher_walks_and_allows_more_and_strikes_out_fewer() {
        let fresh = PitcherRates {
            k: 0.2,
            bb: 0.2,
            hbp: 0.01,
            hr: 0.2,
            h: 0.2,
        };
        // Odds 0.25 times 2 is 0.5, a rate of 1/3. Strikeouts: odds 0.25 halved is 0.125, a rate of 1/9.
        let tired = tired_pitcher_rates(&fresh, 20);
        assert!((tired.bb - 1.0 / 3.0).abs() < 1e-12);
        assert!((tired.hr - 1.0 / 3.0).abs() < 1e-12);
        assert!((tired.h - 1.0 / 3.0).abs() < 1e-12);
        assert!((tired.k - 1.0 / 9.0).abs() < 1e-12);
        assert!((tired.hbp - 0.01).abs() < 1e-12);

        let first = tired_pitcher_rates(&fresh, 0);
        assert!(first.h > fresh.h && first.h < tired.h);
        assert!(first.k < fresh.k && first.k > tired.k);
    }

    #[test]
    fn a_zero_rate_stays_zero() {
        let rates = PitcherRates {
            k: 0.0,
            bb: 0.0,
            hbp: 0.0,
            hr: 0.0,
            h: 0.0,
        };
        assert_eq!(tired_pitcher_rates(&rates, 3), rates);
    }
}
