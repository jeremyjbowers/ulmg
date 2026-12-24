//! Stateless at-bat simulator.
//!
//! Same inputs do not have to produce the same result. Nothing in here is stored.
//! A bunt or an intentional walk is resolved only when that call is present.
//! A ball-in-play out is a ground out, fly out, or line out, drawn from the batted-ball mix,
//! and runners move by the rules on `advance_on_out`.
//! Some of those outs are a reached-on-error instead: the batter is safe and a fielder is charged.

use rand::rngs::StdRng;
use rand::seq::SliceRandom;
use rand::{Rng, SeedableRng};

use crate::fatigue::scale_odds;
use crate::model::{
    Base, BaseOutRunChange, BaserunningEvent, Bases, BattedBallRates, CallNote, ChargedError,
    Count, Dice, Fielder, Fielding, HitterRates, HoldRunner, PaInput, PaResult, Park, Pitch,
    PitchKind, PitcherRates, PlateOutcome, PlayerId, Position, Running, StealTarget,
};

/// League line used as the odds-ratio baseline, per plate appearance.
/// `h` is hits that are not home runs.
pub const LEAGUE_K: f64 = 0.226;
pub const LEAGUE_BB: f64 = 0.084;
pub const LEAGUE_HBP: f64 = 0.011;
pub const LEAGUE_HR: f64 = 0.031;
pub const LEAGUE_H: f64 = 0.192;

/// League batted-ball mix, as shares of batted balls. The log5 baseline and the default card.
pub const LEAGUE_GB: f64 = 0.43;
pub const LEAGUE_FB: f64 = 0.36;
pub const LEAGUE_LD: f64 = 0.21;

/// Baserunners a point of defense moves, per plate appearance.
/// Four fifths of it moves hits into outs. One fifth moves reached-on-error into outs.
pub const DEFENSE_HIT_DELTA: f64 = 0.002;
/// Share of `DEFENSE_HIT_DELTA` that is errors rather than hits.
pub const DEFENSE_ERROR_SHARE: f64 = 0.20;
/// Reached-on-error per plate appearance at league-average defense.
/// About 1.5 percent of the league ball-in-play-out rate. The card's residual had buried these reaches.
pub const LEAGUE_ERROR_RATE: f64 = 0.007;
/// Share of those reaches that come off each kind of batted ball.
pub const GROUND_ERROR_SHARE: f64 = 0.70;
pub const LINE_ERROR_SHARE: f64 = 0.20;
pub const FLY_ERROR_SHARE: f64 = 0.10;

/// Chance a runner takes one extra base at league speed, or when his speed or the league's is not given.
pub const EXTRA_BASE_RATE: f64 = 0.25;
/// Bounds on the speed-scaled extra-base chance.
pub const EXTRA_BASE_MIN: f64 = 0.05;
pub const EXTRA_BASE_MAX: f64 = 0.60;

pub const BUNT_HIT_RATE: f64 = 0.15;
pub const BUNT_SAC_RATE: f64 = 0.60;
/// Steal success for a runner without a steal-success rating.
pub const STEAL_SUCCESS_RATE: f64 = 0.75;
/// Caught-stealing rate of a league-average catcher, 2024 MLB: 961 / (3617 + 961).
/// A catcher with no throwing line is this rate, so the runner's card rate is unchanged.
pub const LEAGUE_CATCHER_CS_RATE: f64 = 961.0 / (3617.0 + 961.0);
/// MLB managers try a steal on about this share of the times a runner reaches first.
/// An attempt rate at or under it leaves the card's steal success. Above it, the
/// extra tries are the ones a selective manager would have held.
pub const SELECTIVE_STEAL_ATTEMPT_RATE: f64 = 0.11;
/// 2024 MLB tries at second per time reaching first: (3,617 + 961) tries less about 497 at third,
/// over (25,902 + 14,929 + 2,020). A club's own rate at or under it keeps the card rate at second.
/// The few steals of home stay in the 4,081.
pub const SELECTIVE_SECOND_STEAL_ATTEMPT_RATE: f64 = 4081.0 / 42851.0;
/// 2024 MLB tries at third per time reaching first: about 497 (FanGraphs' 2024 pace, 82% safe)
/// over the same 42,851. MLB clubs pick these spots, so a club that goes at third more often
/// than this is past the spots that earn the card rate.
pub const SELECTIVE_THIRD_STEAL_ATTEMPT_RATE: f64 = 497.0 / 42851.0;
/// How much of the catcher-adjusted card rate an attempt above the selective rate is worth.
/// factor = (0.11 / rate) + (1 - 0.11 / rate) * MARGINAL_STEAL_SUCCESS.
pub const MARGINAL_STEAL_SUCCESS: f64 = 0.5;
/// Chance a runner who is going is picked off, before the steal itself is decided.
/// A runner who is not going is not picked off. A steal is still usually the steal, not this.
pub const PICKOFF_ON_STEAL: f64 = 0.04;
/// A tight hold multiplies the odds a runner from first is caught by this. A 79% runner falls to about 74%.
pub const HOLD_TIGHT_CAUGHT_ODDS: f64 = 1.35;
/// Playing behind the runner multiplies those odds by this. A 79% runner rises to about 84%.
pub const PLAY_BEHIND_CAUGHT_ODDS: f64 = 0.7;
/// Chance a runner who goes from first is picked off under a tight hold, and with the first baseman behind him.
pub const HOLD_TIGHT_PICKOFF: f64 = 0.06;
pub const PLAY_BEHIND_PICKOFF: f64 = 0.02;
/// The slide step's cost: under a tight hold the pitcher's walk, hit and home-run odds are multiplied
/// by this and his strikeout odds divided by it, the way a tired pitcher's are. Sized so that, against a
/// runner rated at the league success rate who goes at the league attempt rate, a tight hold gives back
/// in batters about what it takes away in steals (tests/hold_runner.rs).
pub const HOLD_TIGHT_PITCHER_ODDS: f64 = 1.0125;
/// The first baseman playing behind the runner takes hits away: the pitcher's odds of a hit that is
/// not a home run are multiplied by this. Sized the same way as `HOLD_TIGHT_PITCHER_ODDS`.
pub const PLAY_BEHIND_HIT_ODDS: f64 = 0.981;
/// Stolen bases of home and caught stealings: 864 safe and 2,364 caught.
/// Drawn after the pickoff. Not the card rate, and not the ordinary steal prior.
pub const HOME_STEAL_SUCCESS_RATE: f64 = 864.0 / 3228.0;
pub const HIT_AND_RUN_K_KEEP: f64 = 0.5;

/// Ground out, runner on first, fewer than two outs: chance of a double play.
/// Set so league-average games turn two on about 10% of double-play opportunities.
pub const DP_RATE: f64 = 0.52;
/// Ground out, fewer than two outs: chance an unforced runner on third scores.
pub const GB_SCORE_FROM_THIRD: f64 = 0.50;
/// Ground out, fewer than two outs: chance an unforced runner on second takes third.
pub const GB_SECOND_TO_THIRD: f64 = 0.50;
/// Fly out, fewer than two outs: chance the runner on third scores on a sacrifice fly.
pub const SF_RATE: f64 = 0.60;
/// Fly out, fewer than two outs: chance the runner on second takes third.
pub const FLY_SECOND_TO_THIRD: f64 = 0.20;
/// Infield in: share of ground outs that get through for a single.
pub const INFIELD_IN_SINGLE_SHIFT: f64 = 0.10;

/// Balls before a ball in play or a hit by pitch. Weights for 0, 1, 2, 3. Mean 1.0.
const BIP_BALLS: [u32; 4] = [4, 3, 2, 1];
/// Strikes before a ball in play or a hit by pitch. Weights for 0, 1, 2. Mean 1.0.
const BIP_STRIKES: [u32; 3] = [3, 4, 3];
/// Balls before the two strikes of a strikeout. Weights for 0, 1, 2, 3. Mean 0.95.
const STRIKEOUT_BALLS: [u32; 4] = [7, 8, 4, 1];
/// Strikes before ball four of a walk. Weights for 0, 1, 2. Mean 0.70.
const WALK_STRIKES: [u32; 3] = [9, 8, 3];
/// Foul balls once the count has two strikes. Weights for 0, 1, 2. Mean 0.60.
/// With the weights above, a league-average plate appearance runs about 3.62 pitches:
/// 3.18 on a ball in play, 4.55 on a strikeout, 4.79 on a walk.
const FOULS_AT_TWO_STRIKES: [u32; 3] = [11, 6, 3];

#[derive(Debug, Clone, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct OutcomeProbs {
    pub k: f64,
    pub bb: f64,
    pub hbp: f64,
    pub single: f64,
    pub double: f64,
    pub triple: f64,
    pub hr: f64,
    pub bip_out: f64,
}

impl OutcomeProbs {
    pub fn sum(&self) -> f64 {
        self.k
            + self.bb
            + self.hbp
            + self.single
            + self.double
            + self.triple
            + self.hr
            + self.bip_out
    }

    pub fn non_hr_hits(&self) -> f64 {
        self.single + self.double + self.triple
    }

    pub fn batting_average(&self) -> f64 {
        let hits = self.non_hr_hits() + self.hr;
        let at_bats = hits + self.k + self.bip_out;
        if at_bats == 0.0 {
            0.0
        } else {
            hits / at_bats
        }
    }
}

pub fn card_batting_average(rates: &HitterRates) -> f64 {
    let hits = rates.hits();
    let at_bats = 1.0 - rates.bb - rates.hbp;
    if at_bats <= 0.0 {
        0.0
    } else {
        hits / at_bats
    }
}

fn odds(rate: f64) -> f64 {
    if rate <= 0.0 {
        return 0.0;
    }
    if rate >= 1.0 {
        return 1.0e12;
    }
    rate / (1.0 - rate)
}

/// Odds-ratio matchup. A pitcher equal to the league line returns the hitter's rate.
pub fn log5(batter: f64, pitcher: f64, league: f64) -> f64 {
    let league_odds = odds(league);
    if league_odds == 0.0 {
        return batter.clamp(0.0, 1.0);
    }
    let combined = odds(batter) * odds(pitcher) / league_odds;
    if !combined.is_finite() {
        return 1.0;
    }
    combined / (1.0 + combined)
}

/// Matchup, park, and defense. wRC+ is not an input. Weather is not an input.
///
/// Singles, doubles, triples and home runs scale by their own park factors.
/// An event with no factor uses the park's run factor, so a park that only has
/// a run factor still scales every hit the way it used to. A factor of 1 leaves
/// that event where the matchup put it.
pub fn outcome_probabilities(
    hitter: &HitterRates,
    pitcher: &PitcherRates,
    defense: f64,
    park: &Park,
) -> OutcomeProbs {
    let mut k = log5(hitter.k, pitcher.k, LEAGUE_K);
    let mut bb = log5(hitter.bb, pitcher.bb, LEAGUE_BB);
    let mut hbp = log5(hitter.hbp, pitcher.hbp, LEAGUE_HBP);
    let mut hr = log5(hitter.hr, pitcher.hr, LEAGUE_HR);
    let mut hits = log5(hitter.non_hr_hits(), pitcher.h, LEAGUE_H);

    let matched = k + bb + hbp + hr + hits;
    let mut bip = if matched >= 1.0 {
        let scale = 1.0 / matched;
        k *= scale;
        bb *= scale;
        hbp *= scale;
        hr *= scale;
        hits *= scale;
        0.0
    } else {
        1.0 - matched
    };

    let denom = hitter.non_hr_hits();
    let (single_share, double_share, triple_share) = if denom <= 1e-12 {
        (1.0, 0.0, 0.0)
    } else {
        (
            hitter.single / denom,
            hitter.double / denom,
            hitter.triple / denom,
        )
    };

    let mut single = hits * single_share * park.event_factor(park.single_factor);
    let mut double = hits * double_share * park.event_factor(park.double_factor);
    let mut triple = hits * triple_share * park.event_factor(park.triple_factor);
    hr *= park.event_factor(park.hr_factor);

    let scaled = k + bb + hbp + hr + single + double + triple + bip;
    if scaled > 0.0 {
        let scale = 1.0 / scaled;
        k *= scale;
        bb *= scale;
        hbp *= scale;
        hr *= scale;
        single *= scale;
        double *= scale;
        triple *= scale;
        bip *= scale;
    }

    let hits = single + double + triple;
    // The rest of the defense movement is reached-on-error, drawn later from the outs.
    let delta = defense * DEFENSE_HIT_DELTA * (1.0 - DEFENSE_ERROR_SHARE);
    let (single, double, triple, bip) = if delta >= 0.0 {
        let shift = delta.min(hits);
        let (single, double, triple) = scale_hits(
            single,
            double,
            triple,
            hits,
            hits - shift,
            single_share,
            double_share,
            triple_share,
        );
        (single, double, triple, bip + shift)
    } else {
        let shift = (-delta).min(bip);
        let (single, double, triple) = scale_hits(
            single,
            double,
            triple,
            hits,
            hits + shift,
            single_share,
            double_share,
            triple_share,
        );
        (single, double, triple, bip - shift)
    };

    OutcomeProbs {
        k,
        bb,
        hbp,
        single,
        double,
        triple,
        hr,
        bip_out: bip,
    }
}

/// Move the non-home-run hits to `next` without changing how they are split.
/// With nothing to split, the hitter's own shares receive the new hits.
fn scale_hits(
    single: f64,
    double: f64,
    triple: f64,
    hits: f64,
    next: f64,
    single_share: f64,
    double_share: f64,
    triple_share: f64,
) -> (f64, f64, f64) {
    if hits > 0.0 {
        let ratio = next / hits;
        (single * ratio, double * ratio, triple * ratio)
    } else if next > 0.0 {
        (
            next * single_share,
            next * double_share,
            next * triple_share,
        )
    } else {
        (single, double, triple)
    }
}

/// Ground, fly, and line shares for this matchup: log5 of each rate, rescaled to sum to 1.
pub fn batted_ball_mix(hitter: &BattedBallRates, pitcher: &BattedBallRates) -> BattedBallRates {
    let gb = log5(hitter.gb, pitcher.gb, LEAGUE_GB);
    let fb = log5(hitter.fb, pitcher.fb, LEAGUE_FB);
    let ld = log5(hitter.ld, pitcher.ld, LEAGUE_LD);
    let total = gb + fb + ld;
    if total <= 0.0 {
        return BattedBallRates::default();
    }
    BattedBallRates {
        gb: gb / total,
        fb: fb / total,
        ld: ld / total,
    }
}

/// Reached-on-error per plate appearance. A good defense makes fewer. A bad one makes more.
pub fn error_rate(defense: f64) -> f64 {
    (LEAGUE_ERROR_RATE - defense * DEFENSE_HIT_DELTA * DEFENSE_ERROR_SHARE).clamp(0.0, 0.05)
}

/// Chance this kind of ball-in-play out is a reached-on-error instead.
///
/// `bip_out` is the plate-appearance probability of any ball-in-play out, and `mix` is
/// how those outs split. The product of the two keeps the plate-appearance rate at `error_rate`.
pub fn error_chance(kind: PlateOutcome, defense: f64, bip_out: f64, mix: &BattedBallRates) -> f64 {
    let (share, portion) = match kind {
        PlateOutcome::GroundOut => (GROUND_ERROR_SHARE, mix.gb),
        PlateOutcome::LineOut => (LINE_ERROR_SHARE, mix.ld),
        PlateOutcome::FlyOut => (FLY_ERROR_SHARE, mix.fb),
        _ => return 0.0,
    };
    let opportunities = bip_out * portion;
    if opportunities <= 1e-12 {
        return 0.0;
    }
    (share * error_rate(defense) / opportunities).clamp(0.0, 1.0)
}

/// How often each position is charged, before the batted-ball bias and the glove.
/// The shares are the shape of a major-league season and sum to 1.
fn position_error_weight(position: Position) -> f64 {
    match position {
        Position::Pitcher => 0.16,
        Position::Catcher => 0.09,
        Position::First => 0.10,
        Position::Second => 0.12,
        Position::Third => 0.13,
        Position::Shortstop => 0.18,
        Position::Left => 0.08,
        Position::Center => 0.06,
        Position::Right => 0.08,
        Position::Dh => 0.0,
    }
}

fn error_weight(position: Position, kind: PlateOutcome, rating: f64) -> f64 {
    let outfield = matches!(
        position,
        Position::Left | Position::Center | Position::Right
    );
    let place = match kind {
        PlateOutcome::FlyOut => {
            if outfield {
                4.0
            } else {
                0.2
            }
        }
        PlateOutcome::GroundOut => {
            if outfield {
                0.15
            } else {
                3.0
            }
        }
        _ => 1.0,
    };
    // Rating is fielding runs / 10. A point better than average is charged half as often.
    let glove = (1.0 - rating * 0.5).clamp(0.25, 2.5);
    position_error_weight(position) * place * glove
}

/// The fielder charged with this error, or None when the defense has nobody to charge.
pub fn charge_error(
    rng: &mut impl Rng,
    fielders: &[Fielder],
    kind: PlateOutcome,
) -> Option<ChargedError> {
    let weights: Vec<f64> = fielders
        .iter()
        .map(|fielder| error_weight(fielder.position, kind, fielder.rating))
        .collect();
    let total: f64 = weights.iter().sum();
    if total <= 0.0 {
        return None;
    }
    let mut roll = rng.gen::<f64>() * total;
    for (fielder, weight) in fielders.iter().zip(weights) {
        roll -= weight;
        if roll <= 0.0 {
            return Some(ChargedError {
                fielder_id: fielder.id.clone(),
                fielder_name: fielder.name.clone(),
                position: fielder.position,
            });
        }
    }
    fielders.last().map(|fielder| ChargedError {
        fielder_id: fielder.id.clone(),
        fielder_name: fielder.name.clone(),
        position: fielder.position,
    })
}

/// The outcome a roll in [0, 1) reads on the table, top to bottom.
pub fn read_outcome(probs: &OutcomeProbs, roll: f64) -> PlateOutcome {
    let table = [
        (PlateOutcome::Strikeout, probs.k),
        (PlateOutcome::Walk, probs.bb),
        (PlateOutcome::HitByPitch, probs.hbp),
        (PlateOutcome::Single, probs.single),
        (PlateOutcome::Double, probs.double),
        (PlateOutcome::Triple, probs.triple),
        (PlateOutcome::HomeRun, probs.hr),
        (PlateOutcome::BipOut, probs.bip_out),
    ];
    let mut cursor = 0.0;
    for (outcome, probability) in table {
        cursor += probability;
        if roll < cursor {
            return outcome;
        }
    }
    PlateOutcome::BipOut
}

/// The table this plate appearance would read in a neutral park, hit-and-run included.
fn neutral_park_table(input: &PaInput, hit_and_run: bool) -> OutcomeProbs {
    let mut probs = outcome_probabilities(
        &input.rates,
        &input.pitcher,
        input.defense,
        &Park::default(),
    );
    if hit_and_run {
        apply_hit_and_run(&mut probs);
    }
    probs
}

/// Halve the strikeout rate and give that mass to hits and ball-in-play outs.
pub fn apply_hit_and_run(probs: &mut OutcomeProbs) {
    let removed = probs.k * (1.0 - HIT_AND_RUN_K_KEEP);
    probs.k -= removed;
    let contact = probs.non_hr_hits() + probs.bip_out;
    if contact <= 0.0 {
        probs.single += removed;
        return;
    }
    let hit_share = probs.non_hr_hits() / contact;
    let added_hits = removed * hit_share;
    probs.bip_out += removed - added_hits;
    if probs.non_hr_hits() <= 0.0 {
        probs.single += added_hits;
        return;
    }
    let single = probs.single;
    let double = probs.double;
    let triple = probs.triple;
    let denom = single + double + triple;
    probs.single += added_hits * (single / denom);
    probs.double += added_hits * (double / denom);
    probs.triple += added_hits * (triple / denom);
}

/// What the log should say about a hit-and-run that was on for this at-bat.
/// A hit is the call succeeding. A strikeout is it failing. Any other result was still the call.
fn hit_and_run_note(outcome: PlateOutcome) -> CallNote {
    if outcome == PlateOutcome::Strikeout {
        CallNote::HitAndRunFailed
    } else if outcome.is_hit() {
        CallNote::HitAndRunSucceeded
    } else {
        CallNote::HitAndRun
    }
}

fn noted(
    call_note: Option<CallNote>,
    hit_and_run: bool,
    outcome: PlateOutcome,
) -> Option<CallNote> {
    if hit_and_run {
        Some(hit_and_run_note(outcome))
    } else {
        call_note
    }
}

pub fn steal_target(bases: &Bases) -> Option<StealTarget> {
    if bases.first.is_some() && bases.second.is_none() {
        Some(StealTarget::Second)
    } else if bases.second.is_some() && bases.third.is_none() {
        Some(StealTarget::Third)
    } else {
        None
    }
}

/// The runner's steal-success rating, or `STEAL_SUCCESS_RATE` without one.
pub fn steal_success_rate(rating: Option<f64>) -> f64 {
    rating.unwrap_or(STEAL_SUCCESS_RATE)
}

/// 1 at or under `SELECTIVE_STEAL_ATTEMPT_RATE`. Above it, the extra attempts are worth
/// `MARGINAL_STEAL_SUCCESS` of the card rate and the selective share keeps the card rate.
pub fn attempt_success_factor(attempt_rate: Option<f64>) -> f64 {
    selective_success_factor(attempt_rate, SELECTIVE_STEAL_ATTEMPT_RATE)
}

/// 1 at or under `selective`. Above it, the share of tries past `selective` is worth
/// `MARGINAL_STEAL_SUCCESS` of the card rate and the rest keep the card rate.
pub fn selective_success_factor(attempt_rate: Option<f64>, selective: f64) -> f64 {
    let Some(rate) = attempt_rate else {
        return 1.0;
    };
    if !rate.is_finite() || rate <= selective {
        return 1.0;
    }
    let selective_share = selective / rate;
    selective_share + (1.0 - selective_share) * MARGINAL_STEAL_SUCCESS
}

/// Card rate, moved by the catcher's caught-stealing rate, then by the attempt-rate factor.
/// No catcher rate is the league rate, which leaves the card rate. Outs scale by
/// catcher_cs / league_cs, and the result is clamped to 0–1.
pub fn adjusted_steal_success(
    rating: Option<f64>,
    catcher_cs: Option<f64>,
    attempt_rate: Option<f64>,
) -> f64 {
    (catcher_steal_success(rating, catcher_cs) * attempt_success_factor(attempt_rate))
        .clamp(0.0, 1.0)
}

/// Card rate moved by the catcher's caught-stealing rate alone.
fn catcher_steal_success(rating: Option<f64>, catcher_cs: Option<f64>) -> f64 {
    let base = steal_success_rate(rating);
    let cs = catcher_cs.unwrap_or(LEAGUE_CATCHER_CS_RATE);
    let outs = ((1.0 - base) * (cs / LEAGUE_CATCHER_CS_RATE)).clamp(0.0, 1.0);
    1.0 - outs
}

/// Success toward second or third before the hold. With the batting club's own rate for that
/// base, the card rate moved by the catcher is measured against that base's MLB rate. Without
/// one, the league season rate against `SELECTIVE_STEAL_ATTEMPT_RATE`, the same draw for both bases.
pub fn base_steal_success(rating: Option<f64>, running: &Running, target: StealTarget) -> f64 {
    let club = match target {
        StealTarget::Second => running
            .second_steal_attempt_rate
            .map(|rate| (rate, SELECTIVE_SECOND_STEAL_ATTEMPT_RATE)),
        StealTarget::Third => running
            .third_steal_attempt_rate
            .map(|rate| (rate, SELECTIVE_THIRD_STEAL_ATTEMPT_RATE)),
        StealTarget::Home => None,
    };
    match club {
        Some((rate, selective)) => (catcher_steal_success(rating, running.catcher_cs)
            * selective_success_factor(Some(rate), selective))
        .clamp(0.0, 1.0),
        None => adjusted_steal_success(rating, running.catcher_cs, running.steal_attempt_rate),
    }
}

/// The hold a steal toward `target` runs into: the fielding club's for the runner from first
/// while second was open when the play began, and Hold for any other base.
fn hold_on(input: &PaInput, target: StealTarget) -> HoldRunner {
    if target == StealTarget::Second && holding_first(&input.situation.bases) {
        input.running.hold_runner
    } else {
        HoldRunner::Hold
    }
}

/// True when the first baseman is holding: a runner on first and second open.
pub fn holding_first(bases: &Bases) -> bool {
    bases.first.is_some() && bases.second.is_none()
}

/// A steal of second's success under the fielding club's hold. Hold leaves it. The others
/// scale the odds the runner is caught, so a sure thing or a sure out stays that way.
pub fn held_steal_success(success: f64, hold: HoldRunner) -> f64 {
    let caught_odds = match hold {
        HoldRunner::Hold => return success,
        HoldRunner::Tight => HOLD_TIGHT_CAUGHT_ODDS,
        HoldRunner::Behind => PLAY_BEHIND_CAUGHT_ODDS,
    };
    1.0 - scale_odds(1.0 - success, caught_odds)
}

/// Chance a runner going from first is picked off under the fielding club's hold.
pub fn pickoff_on_steal(hold: HoldRunner) -> f64 {
    match hold {
        HoldRunner::Hold => PICKOFF_ON_STEAL,
        HoldRunner::Tight => HOLD_TIGHT_PICKOFF,
        HoldRunner::Behind => PLAY_BEHIND_PICKOFF,
    }
}

/// The pitcher's card for a batter while the first baseman holds the runner. Hold leaves it.
pub fn held_pitcher_rates(rates: &PitcherRates, hold: HoldRunner) -> PitcherRates {
    match hold {
        HoldRunner::Hold => rates.clone(),
        HoldRunner::Tight => PitcherRates {
            k: scale_odds(rates.k, 1.0 / HOLD_TIGHT_PITCHER_ODDS),
            bb: scale_odds(rates.bb, HOLD_TIGHT_PITCHER_ODDS),
            hbp: rates.hbp,
            hr: scale_odds(rates.hr, HOLD_TIGHT_PITCHER_ODDS),
            h: scale_odds(rates.h, HOLD_TIGHT_PITCHER_ODDS),
        },
        HoldRunner::Behind => PitcherRates {
            h: scale_odds(rates.h, PLAY_BEHIND_HIT_ODDS),
            ..rates.clone()
        },
    }
}

/// `EXTRA_BASE_RATE * runner Spd / league Spd`, clamped to `EXTRA_BASE_MIN..=EXTRA_BASE_MAX`.
/// Without both speeds this is `EXTRA_BASE_RATE`.
pub fn extra_base_chance(runner_spd: Option<f64>, league_spd: Option<f64>) -> f64 {
    match (runner_spd, league_spd) {
        (Some(runner), Some(league)) if league > 0.0 => {
            (EXTRA_BASE_RATE * runner / league).clamp(EXTRA_BASE_MIN, EXTRA_BASE_MAX)
        }
        _ => EXTRA_BASE_RATE,
    }
}

fn checked_base_open(bases: &Bases, target: StealTarget) -> bool {
    match target {
        StealTarget::Second => bases.second.is_none(),
        StealTarget::Third => bases.third.is_none(),
        StealTarget::Home => true,
    }
}

fn steal_runner(bases: &Bases, target: StealTarget) -> Option<&PlayerId> {
    match target {
        StealTarget::Second => bases.first.as_ref(),
        StealTarget::Third => bases.second.as_ref(),
        StealTarget::Home => bases.third.as_ref(),
    }
}

pub fn apply_steal(bases: &Bases, target: StealTarget, success: bool) -> (Bases, BaserunningEvent) {
    let (mut next, runner, to) = take_runner(bases, target);
    if success {
        match to {
            Base::Second => next.second = Some(runner.clone()),
            Base::Third => next.third = Some(runner.clone()),
            Base::Home | Base::First => {}
        }
        (next, BaserunningEvent::StolenBase { runner, to })
    } else {
        (next, BaserunningEvent::CaughtStealing { runner, at: to })
    }
}

fn apply_pickoff(bases: &Bases, target: StealTarget) -> (Bases, BaserunningEvent) {
    let (next, runner, at) = take_runner(bases, target);
    (next, BaserunningEvent::PickedOff { runner, at })
}

fn take_runner(bases: &Bases, target: StealTarget) -> (Bases, PlayerId, Base) {
    let mut next = bases.clone();
    let (runner, to) = match target {
        StealTarget::Second => (next.first.take(), Base::Second),
        StealTarget::Third => (next.second.take(), Base::Third),
        StealTarget::Home => (next.third.take(), Base::Home),
    };
    let runner = runner.unwrap_or_else(|| "runner".to_string());
    (next, runner, to)
}

#[derive(Debug, Clone, Copy)]
pub struct AdvanceOptions {
    pub take_extra_base: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Advancement {
    pub bases: Bases,
    pub outs_added: u8,
    pub runs_scored: u8,
    pub events: Vec<BaserunningEvent>,
    pub batter_completed: bool,
}

fn score(runner: PlayerId, runs: &mut u8, events: &mut Vec<BaserunningEvent>) {
    *runs += 1;
    events.push(BaserunningEvent::Scored { runner });
}

/// How runners move on a finished batter outcome. Extra-base chances are decided by the caller.
pub fn advance(
    bases: &Bases,
    batter: &str,
    outcome: PlateOutcome,
    outs_before: u8,
    options: AdvanceOptions,
) -> Advancement {
    let first = bases.first.clone();
    let second = bases.second.clone();
    let third = bases.third.clone();
    let mut events = Vec::new();
    let mut runs = 0u8;
    let mut next = Bases::empty();

    let (outs_added, batter_completed) = match outcome {
        PlateOutcome::CaughtStealing | PlateOutcome::PickedOff => {
            return Advancement {
                bases: bases.clone(),
                outs_added: 1,
                runs_scored: 0,
                events,
                batter_completed: false,
            };
        }
        PlateOutcome::HeldSteal => {
            return Advancement {
                bases: bases.clone(),
                outs_added: 0,
                runs_scored: 0,
                events,
                batter_completed: false,
            };
        }
        PlateOutcome::Strikeout | PlateOutcome::BipOut | PlateOutcome::BuntOut => {
            next = bases.clone();
            (1, true)
        }
        PlateOutcome::GroundOut
        | PlateOutcome::FlyOut
        | PlateOutcome::LineOut
        | PlateOutcome::GroundedIntoDoublePlay
        | PlateOutcome::SacrificeFly => {
            return advance_on_out(
                bases,
                batter,
                outcome,
                outs_before,
                OutAdvanceOptions::default(),
            );
        }
        PlateOutcome::Walk
        | PlateOutcome::HitByPitch
        | PlateOutcome::IntentionalWalk
        | PlateOutcome::ReachedOnError => {
            next = bases.clone();
            if first.is_some() {
                if second.is_some() {
                    if let Some(runner) = third.clone() {
                        score(runner, &mut runs, &mut events);
                    }
                    next.third = second.clone();
                }
                next.second = first.clone();
            }
            next.first = Some(batter.to_string());
            (0, true)
        }
        PlateOutcome::Single | PlateOutcome::BuntSingle => {
            if let Some(runner) = third.clone() {
                score(runner, &mut runs, &mut events);
            }
            if let Some(runner) = second.clone() {
                score(runner, &mut runs, &mut events);
            }
            if let Some(runner) = first.clone() {
                if options.take_extra_base {
                    next.third = Some(runner.clone());
                    events.push(BaserunningEvent::TookExtraBase {
                        runner,
                        to: Base::Third,
                    });
                } else {
                    next.second = Some(runner);
                }
            }
            next.first = Some(batter.to_string());
            (0, true)
        }
        PlateOutcome::Double => {
            if let Some(runner) = third.clone() {
                score(runner, &mut runs, &mut events);
            }
            if let Some(runner) = second.clone() {
                score(runner, &mut runs, &mut events);
            }
            if let Some(runner) = first.clone() {
                if options.take_extra_base {
                    score(runner, &mut runs, &mut events);
                } else {
                    next.third = Some(runner);
                }
            }
            next.second = Some(batter.to_string());
            (0, true)
        }
        PlateOutcome::Triple => {
            if let Some(runner) = third.clone() {
                score(runner, &mut runs, &mut events);
            }
            if let Some(runner) = second.clone() {
                score(runner, &mut runs, &mut events);
            }
            if let Some(runner) = first.clone() {
                score(runner, &mut runs, &mut events);
            }
            next.third = Some(batter.to_string());
            (0, true)
        }
        PlateOutcome::HomeRun => {
            if let Some(runner) = third.clone() {
                score(runner, &mut runs, &mut events);
            }
            if let Some(runner) = second.clone() {
                score(runner, &mut runs, &mut events);
            }
            if let Some(runner) = first.clone() {
                score(runner, &mut runs, &mut events);
            }
            score(batter.to_string(), &mut runs, &mut events);
            (0, true)
        }
        PlateOutcome::BuntSacrifice => {
            if outs_before >= 2 || !bases.any() {
                next = bases.clone();
            } else {
                if let Some(runner) = third.clone() {
                    score(runner, &mut runs, &mut events);
                }
                next.third = second.clone();
                next.second = first.clone();
            }
            (1, true)
        }
    };

    Advancement {
        bases: next,
        outs_added,
        runs_scored: runs,
        events,
        batter_completed,
    }
}

/// Chances the caller already rolled for runners on a batted-ball out.
#[derive(Debug, Clone, Copy, Default)]
pub struct OutAdvanceOptions {
    /// An unforced runner on third scores on a ground out.
    pub score_from_third: bool,
    /// The runner on second takes third on a ground out or a fly out, when third is open.
    pub second_to_third: bool,
    /// The infield is in: the runner on third does not score on a ground out.
    pub infield_in: bool,
}

/// How runners move on a ground out, fly out, line out, double play, or sacrifice fly.
///
/// With two outs the out ends the inning and nobody moves. A double play removes the
/// runner from first. A sacrifice fly scores the runner from third.
pub fn advance_on_out(
    bases: &Bases,
    batter: &str,
    outcome: PlateOutcome,
    outs_before: u8,
    options: OutAdvanceOptions,
) -> Advancement {
    let mut next = bases.clone();
    let mut events = Vec::new();
    let mut runs = 0u8;
    let mut outs_added = 1u8;

    if outs_before < 2 {
        match outcome {
            PlateOutcome::GroundedIntoDoublePlay => {
                next.first = None;
                outs_added = 2;
                if outs_before == 0 {
                    if !options.infield_in {
                        if let Some(runner) = next.third.take() {
                            score(runner, &mut runs, &mut events);
                        }
                    }
                    move_second_to_open_third(&mut next);
                }
            }
            PlateOutcome::GroundOut => {
                let forced_to_second = bases.first.is_some();
                let forced_to_third = forced_to_second && bases.second.is_some();
                let forced_home = forced_to_third && bases.third.is_some();
                if forced_home && options.infield_in {
                    // The play goes home: the runner from third is out and the batter is on first.
                    next.third = next.second.take();
                    next.second = next.first.take();
                    next.first = Some(batter.to_string());
                } else {
                    if forced_home || (options.score_from_third && !options.infield_in) {
                        if let Some(runner) = next.third.take() {
                            score(runner, &mut runs, &mut events);
                        }
                    }
                    if forced_to_third || options.second_to_third {
                        move_second_to_open_third(&mut next);
                    }
                    if forced_to_second {
                        next.second = next.first.take();
                    }
                }
            }
            PlateOutcome::SacrificeFly => {
                if let Some(runner) = next.third.take() {
                    score(runner, &mut runs, &mut events);
                }
                if options.second_to_third {
                    move_second_to_open_third(&mut next);
                }
            }
            PlateOutcome::FlyOut if options.second_to_third => {
                move_second_to_open_third(&mut next);
            }
            _ => {}
        }
    }

    Advancement {
        bases: next,
        outs_added,
        runs_scored: runs,
        events,
        batter_completed: true,
    }
}

fn move_second_to_open_third(bases: &mut Bases) {
    if bases.third.is_none() {
        bases.third = bases.second.take();
    }
}

pub struct Sim {
    rng: StdRng,
}

impl Sim {
    pub fn from_seed(seed: u64) -> Self {
        Self {
            rng: StdRng::seed_from_u64(seed),
        }
    }

    pub fn from_entropy() -> Self {
        Self {
            rng: StdRng::from_entropy(),
        }
    }

    pub fn resolve(&mut self, input: &PaInput) -> PaResult {
        // Received and unused. wRC+ feeds fatigue in the state machine. Weather has no effect.
        // Fatigue is part of the situation and does not change the draw.
        let _unused = (
            input.wrc_plus,
            input.situation.pitcher_fatigue,
            input.situation.pitcher_ceiling,
            input.weather.as_deref(),
            input.situation.postseason,
        );
        // While the first baseman holds the runner, the batter faces the pitcher the hold leaves.
        let held;
        let input = if holding_first(&input.situation.bases)
            && input.running.hold_runner != HoldRunner::Hold
        {
            held = PaInput {
                pitcher: held_pitcher_rates(&input.pitcher, input.running.hold_runner),
                ..input.clone()
            };
            &held
        } else {
            input
        };

        let bases = input.situation.bases.clone();
        let events = Vec::new();
        let outs_from_running = 0u8;
        let mut call_note = None;

        if input.calls.steal && !input.calls.hit_and_run {
            if !input.running.steal_targets.is_empty() {
                // The checked set replaces the inferred base. It does not fall through to that base.
                if let Some(result) = self.resolve_checked_steals(input) {
                    return result;
                }
                call_note = Some(CallNote::StealHeld);
            } else if let Some(target) = steal_target(&bases) {
                let rating = steal_runner(&bases, target)
                    .and_then(|runner| input.running.runners.for_runner(runner))
                    .and_then(|rating| rating.steal_success);
                // A runner who is going can be picked off before he goes. One who is not going cannot.
                // The try ends here. The batter is a later call, so these two rolls are the whole play.
                let hold = hold_on(input, target);
                let picked_off = self.rng.gen::<f64>() < pickoff_on_steal(hold);
                if picked_off {
                    let (next, event) = apply_pickoff(&bases, target);
                    return self.runner_play(
                        input,
                        PlateOutcome::PickedOff,
                        next,
                        vec![event],
                        1,
                        0,
                        false,
                    );
                }
                let success = self.rng.gen::<f64>()
                    < held_steal_success(base_steal_success(rating, &input.running, target), hold);
                let (next, event) = apply_steal(&bases, target, success);
                if !success {
                    return self.runner_play(
                        input,
                        PlateOutcome::CaughtStealing,
                        next,
                        vec![event],
                        1,
                        0,
                        false,
                    );
                }
                let offer_third = matches!(target, StealTarget::Second)
                    && next.third.is_none()
                    && input.situation.outs < 3;
                return self.runner_play(
                    input,
                    PlateOutcome::HeldSteal,
                    next,
                    vec![event],
                    0,
                    0,
                    offer_third,
                );
            } else {
                call_note = Some(CallNote::StealHeld);
            }
        }

        if input.calls.intentional_walk {
            let adv = advance(
                &bases,
                &input.hitter_id,
                PlateOutcome::IntentionalWalk,
                input.situation.outs + outs_from_running,
                AdvanceOptions {
                    take_extra_base: false,
                },
            );
            return self.package(
                input,
                PlateOutcome::IntentionalWalk,
                merge(outs_from_running, events, adv),
                call_note,
            );
        }

        if input.calls.bunt {
            let outcome = self.draw_bunt(&bases, input.situation.outs + outs_from_running);
            let adv = advance(
                &bases,
                &input.hitter_id,
                outcome,
                input.situation.outs + outs_from_running,
                AdvanceOptions {
                    take_extra_base: false,
                },
            );
            return self.package(
                input,
                outcome,
                merge(outs_from_running, events, adv),
                call_note,
            );
        }

        let hit_and_run = input.calls.hit_and_run && input.situation.bases.first.is_some();
        if input.calls.hit_and_run && !hit_and_run {
            call_note = Some(CallNote::HitAndRunNoRunner);
        }
        let mut probs =
            outcome_probabilities(&input.rates, &input.pitcher, input.defense, &input.park);
        if hit_and_run {
            apply_hit_and_run(&mut probs);
        }
        let (drawn, roll) = self.draw_outcome(&probs);
        let mut outcome = drawn;
        let dice = Dice {
            roll,
            probabilities: probs.clone(),
            neutral_park: neutral_park_table(input, hit_and_run),
            park: input.park.clone(),
        };
        if outcome == PlateOutcome::BipOut {
            let outs = input.situation.outs + outs_from_running;
            let infield_in = input.calls.infield_in && bases.third.is_some() && outs < 2;
            let mix = batted_ball_mix(&input.hitter_batted_balls, &input.pitcher_batted_balls);
            let kind = self.draw_batted_ball_out(&mix);
            if self.rng.gen::<f64>() < error_chance(kind, input.defense, probs.bip_out, &mix) {
                let charged = charge_error(&mut self.rng, &input.fielders, kind);
                let adv = advance(
                    &bases,
                    &input.hitter_id,
                    PlateOutcome::ReachedOnError,
                    outs,
                    AdvanceOptions {
                        take_extra_base: false,
                    },
                );
                let mut result = self.package(
                    input,
                    PlateOutcome::ReachedOnError,
                    merge(outs_from_running, events, adv),
                    noted(call_note, hit_and_run, PlateOutcome::ReachedOnError),
                );
                result.fielding.error = charged;
                result.dice = Some(dice);
                return result;
            }
            if kind == PlateOutcome::GroundOut
                && infield_in
                && self.rng.gen::<f64>() < INFIELD_IN_SINGLE_SHIFT
            {
                outcome = PlateOutcome::Single;
            } else {
                let (out, options) = self.roll_runners_on_out(kind, &bases, outs, infield_in);
                let adv = advance_on_out(&bases, &input.hitter_id, out, outs, options);
                let mut result = self.package(
                    input,
                    out,
                    merge(outs_from_running, events, adv),
                    noted(call_note, hit_and_run, out),
                );
                result.dice = Some(dice);
                return result;
            }
        }
        let take_extra =
            self.take_extra_base(outcome, &bases, input.calls.hit_and_run, &input.running);
        let adv = advance(
            &bases,
            &input.hitter_id,
            outcome,
            input.situation.outs + outs_from_running,
            AdvanceOptions {
                take_extra_base: take_extra,
            },
        );
        let mut result = self.package(
            input,
            outcome,
            merge(outs_from_running, events, adv),
            noted(call_note, hit_and_run, outcome),
        );
        result.dice = Some(dice);
        result
    }

    fn take_extra_base(
        &mut self,
        outcome: PlateOutcome,
        bases: &Bases,
        hit_and_run: bool,
        running: &Running,
    ) -> bool {
        let chance = matches!(
            outcome,
            PlateOutcome::Single | PlateOutcome::Double | PlateOutcome::BuntSingle
        ) && bases.first.is_some();
        if !chance {
            return false;
        }
        if hit_and_run && matches!(outcome, PlateOutcome::Single | PlateOutcome::BuntSingle) {
            return true;
        }
        let runner_spd = bases
            .first
            .as_deref()
            .and_then(|runner| running.runners.for_runner(runner))
            .and_then(|rating| rating.spd);
        self.rng.gen::<f64>() < extra_base_chance(runner_spd, running.league_spd)
    }

    fn draw_batted_ball_out(&mut self, mix: &BattedBallRates) -> PlateOutcome {
        let roll = self.rng.gen::<f64>();
        if roll < mix.gb {
            PlateOutcome::GroundOut
        } else if roll < mix.gb + mix.fb {
            PlateOutcome::FlyOut
        } else {
            PlateOutcome::LineOut
        }
    }

    /// Decide the double play, the sacrifice fly, and which unforced runners move. With two outs nothing is rolled.
    fn roll_runners_on_out(
        &mut self,
        kind: PlateOutcome,
        bases: &Bases,
        outs: u8,
        infield_in: bool,
    ) -> (PlateOutcome, OutAdvanceOptions) {
        let mut options = OutAdvanceOptions {
            infield_in,
            ..OutAdvanceOptions::default()
        };
        if outs >= 2 {
            return (kind, options);
        }
        match kind {
            PlateOutcome::GroundOut => {
                if bases.first.is_some() {
                    if self.rng.gen::<f64>() < DP_RATE {
                        return (PlateOutcome::GroundedIntoDoublePlay, options);
                    }
                    let third_forced = bases.second.is_some();
                    if bases.third.is_some() && !third_forced && !infield_in {
                        options.score_from_third = self.rng.gen::<f64>() < GB_SCORE_FROM_THIRD;
                    }
                    return (kind, options);
                }
                if bases.third.is_some() && !infield_in {
                    options.score_from_third = self.rng.gen::<f64>() < GB_SCORE_FROM_THIRD;
                }
                if bases.second.is_some() {
                    options.second_to_third = self.rng.gen::<f64>() < GB_SECOND_TO_THIRD;
                }
                (kind, options)
            }
            PlateOutcome::FlyOut => {
                let mut out = kind;
                if bases.third.is_some() && self.rng.gen::<f64>() < SF_RATE {
                    out = PlateOutcome::SacrificeFly;
                }
                if bases.second.is_some() {
                    options.second_to_third = self.rng.gen::<f64>() < FLY_SECOND_TO_THIRD;
                }
                (out, options)
            }
            _ => (kind, options),
        }
    }

    fn draw_bunt(&mut self, bases: &Bases, outs: u8) -> PlateOutcome {
        let roll = self.rng.gen::<f64>();
        if roll < BUNT_HIT_RATE {
            PlateOutcome::BuntSingle
        } else if roll < BUNT_HIT_RATE + BUNT_SAC_RATE && outs < 2 && bases.any() {
            PlateOutcome::BuntSacrifice
        } else {
            PlateOutcome::BuntOut
        }
    }

    /// One roll against the table. The roll comes back too, so the page can show the dice that read it.
    fn draw_outcome(&mut self, probs: &OutcomeProbs) -> (PlateOutcome, f64) {
        let roll = self.rng.gen::<f64>();
        (read_outcome(probs, roll), roll)
    }

    /// The bases the manager checked, from the lead runner back.
    /// A runner rolls only when the base he is taking is empty. Home uses the historical rate.
    /// Second and third use the card draw. Nobody is offered third.
    /// An out does not cancel the other checked runners; each still takes his own rolls.
    fn resolve_checked_steals(&mut self, input: &PaInput) -> Option<PaResult> {
        let targets = &input.running.steal_targets;
        let mut bases = input.situation.bases.clone();
        let mut events = Vec::new();
        let mut outs = 0u8;
        let mut runs = 0u8;
        let mut outcome = PlateOutcome::HeldSteal;

        for target in [StealTarget::Home, StealTarget::Third, StealTarget::Second] {
            if !targets.contains(&target) || !checked_base_open(&bases, target) {
                continue;
            }
            let Some(runner) = steal_runner(&bases, target).cloned() else {
                continue;
            };
            // Same two rolls as a single steal: pickoff, then success. A miss is an out.
            let hold = hold_on(input, target);
            let picked_off = self.rng.gen::<f64>() < pickoff_on_steal(hold);
            if picked_off {
                let (next, event) = apply_pickoff(&bases, target);
                bases = next;
                events.push(event);
                outs += 1;
                outcome = PlateOutcome::PickedOff;
                continue;
            }
            let rate = match target {
                StealTarget::Home => HOME_STEAL_SUCCESS_RATE,
                StealTarget::Second | StealTarget::Third => {
                    let rating = input
                        .running
                        .runners
                        .for_runner(&runner)
                        .and_then(|rating| rating.steal_success);
                    held_steal_success(base_steal_success(rating, &input.running, target), hold)
                }
            };
            let success = self.rng.gen::<f64>() < rate;
            let (next, event) = apply_steal(&bases, target, success);
            bases = next;
            events.push(event);
            if !success {
                outs += 1;
                outcome = PlateOutcome::CaughtStealing;
                continue;
            }
            if target == StealTarget::Home {
                runs = 1;
                events.push(BaserunningEvent::Scored { runner });
            }
        }

        if events.is_empty() {
            return None;
        }
        // A later out still counts, and the half cannot take a fourth out.
        let room = 3u8.saturating_sub(input.situation.outs);
        if outs > room {
            outs = room;
        }
        Some(self.runner_play(input, outcome, bases, events, outs, runs, false))
    }

    /// A tried steal, caught stealing, or pickoff. No pitches and no batter.
    fn runner_play(
        &self,
        input: &PaInput,
        outcome: PlateOutcome,
        bases: Bases,
        events: Vec<BaserunningEvent>,
        outs: u8,
        runs: u8,
        held_for_second: bool,
    ) -> PaResult {
        PaResult {
            batter_id: input.hitter_id.clone(),
            pitcher_id: input.pitcher_id.clone(),
            outcome,
            batter_completed: false,
            change: BaseOutRunChange {
                outs_added: outs,
                runs_scored: runs,
                bases,
            },
            pitches: Vec::new(),
            count: Count::default(),
            baserunning: events,
            fielding: Fielding {
                rating: input.defense,
                in_play: false,
                error: None,
            },
            call_note: None,
            dice: None,
            held_for_second_steal: held_for_second,
            baserunning_only: true,
        }
    }

    fn package(
        &mut self,
        input: &PaInput,
        outcome: PlateOutcome,
        adv: Advancement,
        call_note: Option<CallNote>,
    ) -> PaResult {
        let (pitches, count) = self.pitches_for(outcome);
        let in_play = matches!(
            outcome,
            PlateOutcome::Single
                | PlateOutcome::Double
                | PlateOutcome::Triple
                | PlateOutcome::HomeRun
                | PlateOutcome::BipOut
                | PlateOutcome::GroundOut
                | PlateOutcome::FlyOut
                | PlateOutcome::LineOut
                | PlateOutcome::GroundedIntoDoublePlay
                | PlateOutcome::SacrificeFly
                | PlateOutcome::BuntSingle
                | PlateOutcome::BuntOut
                | PlateOutcome::BuntSacrifice
                | PlateOutcome::ReachedOnError
        );
        PaResult {
            batter_id: input.hitter_id.clone(),
            pitcher_id: input.pitcher_id.clone(),
            outcome,
            batter_completed: adv.batter_completed,
            change: BaseOutRunChange {
                outs_added: adv.outs_added,
                runs_scored: adv.runs_scored,
                bases: adv.bases,
            },
            pitches,
            count,
            baserunning: adv.events,
            fielding: Fielding {
                rating: input.defense,
                in_play,
                error: None,
            },
            call_note,
            dice: None,
            held_for_second_steal: false,
            baserunning_only: false,
        }
    }

    fn pitches_for(&mut self, outcome: PlateOutcome) -> (Vec<Pitch>, Count) {
        match outcome {
            PlateOutcome::IntentionalWalk => four_balls(),
            PlateOutcome::Strikeout => {
                let balls = self.pick_weighted(&STRIKEOUT_BALLS);
                self.sequence(balls, 2, true, PitchKind::SwingingStrike)
            }
            PlateOutcome::Walk => {
                let strikes = self.pick_weighted(&WALK_STRIKES);
                self.sequence(3, strikes, true, PitchKind::Ball)
            }
            PlateOutcome::HitByPitch => {
                let balls = self.pick_weighted(&BIP_BALLS);
                let strikes = self.pick_weighted(&BIP_STRIKES);
                self.sequence(balls, strikes, true, PitchKind::HitByPitch)
            }
            PlateOutcome::CaughtStealing | PlateOutcome::PickedOff => {
                let kind = if self.rng.gen_bool(0.5) {
                    PitchKind::Ball
                } else {
                    PitchKind::CalledStrike
                };
                self.sequence(0, 0, false, kind)
            }
            PlateOutcome::HeldSteal => (Vec::new(), Count::default()),
            _ => {
                let balls = self.pick_weighted(&BIP_BALLS);
                let strikes = self.pick_weighted(&BIP_STRIKES);
                self.sequence(balls, strikes, true, PitchKind::InPlay)
            }
        }
    }

    fn pick_weighted(&mut self, weights: &[u32]) -> u8 {
        let total: u32 = weights.iter().sum();
        let mut roll = self.rng.gen_range(0..total);
        for (index, weight) in weights.iter().enumerate() {
            if roll < *weight {
                return index as u8;
            }
            roll -= weight;
        }
        (weights.len() - 1) as u8
    }

    fn sequence(
        &mut self,
        balls: u8,
        strikes: u8,
        fouls_at_two_strikes: bool,
        final_kind: PitchKind,
    ) -> (Vec<Pitch>, Count) {
        let mut kinds = Vec::new();
        kinds.extend(std::iter::repeat(PitchKind::Ball).take(balls as usize));
        kinds.extend(std::iter::repeat(PitchKind::CalledStrike).take(strikes as usize));
        kinds.shuffle(&mut self.rng);
        let mut built = CountBuilder::default();
        for kind in kinds {
            built.push(kind);
        }
        if fouls_at_two_strikes && built.strikes >= 2 {
            let fouls = self.pick_weighted(&FOULS_AT_TWO_STRIKES);
            for _ in 0..fouls {
                built.push(PitchKind::Foul);
            }
        }
        built.push(final_kind);
        built.finish()
    }
}

fn four_balls() -> (Vec<Pitch>, Count) {
    let mut built = CountBuilder::default();
    for _ in 0..4 {
        built.push(PitchKind::Ball);
    }
    built.finish()
}

fn merge(outs_before: u8, mut earlier: Vec<BaserunningEvent>, adv: Advancement) -> Advancement {
    earlier.extend(adv.events);
    Advancement {
        bases: adv.bases,
        outs_added: outs_before + adv.outs_added,
        runs_scored: adv.runs_scored,
        events: earlier,
        batter_completed: adv.batter_completed,
    }
}

#[derive(Default)]
struct CountBuilder {
    balls: u8,
    strikes: u8,
    pitches: Vec<Pitch>,
}

impl CountBuilder {
    fn push(&mut self, kind: PitchKind) {
        match kind {
            PitchKind::Ball => self.balls = (self.balls + 1).min(4),
            PitchKind::CalledStrike | PitchKind::SwingingStrike => {
                self.strikes = (self.strikes + 1).min(3);
            }
            PitchKind::Foul => {
                if self.strikes < 2 {
                    self.strikes += 1;
                }
            }
            PitchKind::InPlay | PitchKind::HitByPitch => {}
        }
        self.pitches.push(Pitch {
            kind,
            balls: self.balls,
            strikes: self.strikes,
        });
    }

    fn finish(self) -> (Vec<Pitch>, Count) {
        let count = self
            .pitches
            .last()
            .map(|pitch| Count {
                balls: pitch.balls,
                strikes: pitch.strikes,
            })
            .unwrap_or_default();
        (self.pitches, count)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{
        validate_steal_targets, BaseRunners, Half, HoldRunner, Park, PrePaCalls, RunnerRating,
        Running, Situation, StealTarget,
    };

    #[test]
    fn a_park_json_without_event_factors_uses_the_run_factor() {
        let park: Park = serde_json::from_str(r#"{"id":"p","run_factor":1.1}"#).unwrap();
        assert!(park.single_factor.is_none());
        assert!((park.event_factor(park.hr_factor) - 1.1).abs() < 1e-12);
    }

    fn average_park() -> Park {
        Park::default()
    }

    fn run_park(run_factor: f64) -> Park {
        Park {
            run_factor,
            ..Park::default()
        }
    }

    fn average_pitcher() -> PitcherRates {
        PitcherRates {
            k: LEAGUE_K,
            bb: LEAGUE_BB,
            hbp: LEAGUE_HBP,
            hr: LEAGUE_HR,
            h: LEAGUE_H,
        }
    }

    fn stub_300() -> HitterRates {
        HitterRates {
            k: 0.180,
            bb: 0.080,
            hbp: 0.010,
            single: 0.182,
            double: 0.050,
            triple: 0.006,
            hr: 0.035,
            bip_out: 0.457,
        }
    }

    #[test]
    fn league_pitcher_returns_the_hitter_card() {
        let hitter = stub_300();
        let probs = outcome_probabilities(&hitter, &average_pitcher(), 0.0, &average_park());
        assert!((probs.sum() - 1.0).abs() < 1e-9);
        assert!((probs.k - hitter.k).abs() < 1e-9);
        assert!((probs.bb - hitter.bb).abs() < 1e-9);
        assert!((probs.hbp - hitter.hbp).abs() < 1e-9);
        assert!((probs.single - hitter.single).abs() < 1e-9);
        assert!((probs.double - hitter.double).abs() < 1e-9);
        assert!((probs.triple - hitter.triple).abs() < 1e-9);
        assert!((probs.hr - hitter.hr).abs() < 1e-9);
        assert!((probs.bip_out - hitter.bip_out).abs() < 1e-9);
        assert!((probs.batting_average() - 0.300).abs() < 1e-9);
        assert!((card_batting_average(&hitter) - 0.300).abs() < 1e-9);
    }

    #[test]
    fn defense_moves_hits_and_outs_in_the_stated_direction() {
        let hitter = stub_300();
        let pitcher = average_pitcher();
        let even = outcome_probabilities(&hitter, &pitcher, 0.0, &average_park());
        let good = outcome_probabilities(&hitter, &pitcher, 10.0, &average_park());
        let poor = outcome_probabilities(&hitter, &pitcher, -10.0, &average_park());
        assert!(good.non_hr_hits() < even.non_hr_hits());
        assert!(good.bip_out > even.bip_out);
        assert!(poor.non_hr_hits() > even.non_hr_hits());
        assert!(poor.bip_out < even.bip_out);
        assert!((good.hr - even.hr).abs() < 1e-12);
        assert!((good.k - even.k).abs() < 1e-12);
        let moved = even.non_hr_hits() - good.non_hr_hits();
        let expected = 10.0 * DEFENSE_HIT_DELTA * (1.0 - DEFENSE_ERROR_SHARE);
        assert!(
            (moved - expected).abs() < 1e-9,
            "defense moved {moved} of hits, expected {expected}"
        );
    }

    #[test]
    fn neutral_park_is_a_no_op_and_a_higher_factor_raises_home_runs() {
        let hitter = stub_300();
        let pitcher = average_pitcher();
        let neutral = outcome_probabilities(&hitter, &pitcher, 0.0, &average_park());
        let hitter_park = outcome_probabilities(&hitter, &pitcher, 0.0, &run_park(1.2));
        assert!((neutral.hr - hitter.hr).abs() < 1e-9);
        assert!(hitter_park.hr > neutral.hr);
        assert!((hitter_park.sum() - 1.0).abs() < 1e-9);
        let explicit = outcome_probabilities(
            &hitter,
            &pitcher,
            0.0,
            &Park {
                run_factor: 1.2,
                single_factor: Some(1.2),
                double_factor: Some(1.2),
                triple_factor: Some(1.2),
                hr_factor: Some(1.2),
                ..Park::default()
            },
        );
        assert!((explicit.hr - hitter_park.hr).abs() < 1e-12);
        assert!((explicit.double - hitter_park.double).abs() < 1e-12);
    }

    #[test]
    fn coors_scores_more_than_the_trop() {
        let hitter = stub_300();
        let pitcher = average_pitcher();
        let neutral = outcome_probabilities(&hitter, &pitcher, 0.0, &average_park());
        // 2016-2018 park indexes: Coors carries, the Trop suppresses.
        let coors = outcome_probabilities(
            &hitter,
            &pitcher,
            0.0,
            &Park {
                id: "coors".into(),
                run_factor: 1.32,
                single_factor: Some(1.10),
                double_factor: Some(1.30),
                triple_factor: Some(1.77),
                hr_factor: Some(1.19),
            },
        );
        let trop = outcome_probabilities(
            &hitter,
            &pitcher,
            0.0,
            &Park {
                id: "trop".into(),
                run_factor: 0.90,
                single_factor: Some(0.98),
                double_factor: Some(0.82),
                triple_factor: Some(0.98),
                hr_factor: Some(0.95),
            },
        );
        assert!(coors.hr > neutral.hr && neutral.hr > trop.hr);
        assert!(coors.double > neutral.double && neutral.double > trop.double);
        assert!(run_value(&coors) > run_value(&neutral));
        assert!(run_value(&neutral) > run_value(&trop));
        assert!((coors.sum() - 1.0).abs() < 1e-9);
        assert!((trop.sum() - 1.0).abs() < 1e-9);
    }

    #[test]
    fn a_doubles_park_raises_doubles_without_raising_home_runs() {
        let hitter = stub_300();
        let pitcher = average_pitcher();
        let neutral = outcome_probabilities(&hitter, &pitcher, 0.0, &average_park());
        let alley = outcome_probabilities(
            &hitter,
            &pitcher,
            0.0,
            &Park {
                id: "alley".into(),
                double_factor: Some(1.40),
                hr_factor: Some(0.90),
                ..Park::default()
            },
        );
        assert!(alley.double > neutral.double);
        assert!(alley.hr < neutral.hr);
        assert!((alley.sum() - 1.0).abs() < 1e-9);
    }

    fn run_value(probs: &OutcomeProbs) -> f64 {
        0.47 * probs.single
            + 0.78 * probs.double
            + 1.03 * probs.triple
            + 1.40 * probs.hr
            + 0.31 * probs.bb
            + 0.33 * probs.hbp
    }

    #[test]
    fn single_with_a_runner_on_second_scores_him() {
        let bases = Bases {
            first: None,
            second: Some("r2".into()),
            third: None,
        };
        let adv = advance(
            &bases,
            "batter",
            PlateOutcome::Single,
            0,
            AdvanceOptions {
                take_extra_base: false,
            },
        );
        assert_eq!(adv.runs_scored, 1);
        assert_eq!(adv.outs_added, 0);
        assert_eq!(adv.bases.first.as_deref(), Some("batter"));
        assert!(adv.bases.second.is_none());
    }

    #[test]
    fn walk_with_the_bases_loaded_forces_one_run() {
        let bases = Bases {
            first: Some("r1".into()),
            second: Some("r2".into()),
            third: Some("r3".into()),
        };
        let adv = advance(
            &bases,
            "batter",
            PlateOutcome::Walk,
            1,
            AdvanceOptions {
                take_extra_base: false,
            },
        );
        assert_eq!(adv.runs_scored, 1);
        assert_eq!(adv.bases.first.as_deref(), Some("batter"));
        assert_eq!(adv.bases.second.as_deref(), Some("r1"));
        assert_eq!(adv.bases.third.as_deref(), Some("r2"));
    }

    #[test]
    fn walk_keeps_the_runners_it_does_not_force() {
        let options = AdvanceOptions {
            take_extra_base: false,
        };
        let corners = advance(
            &on(true, false, true),
            "batter",
            PlateOutcome::Walk,
            0,
            options,
        );
        assert_eq!(corners.runs_scored, 0);
        assert_eq!(corners.bases.first.as_deref(), Some("batter"));
        assert_eq!(corners.bases.second.as_deref(), Some("r1"));
        assert_eq!(corners.bases.third.as_deref(), Some("r3"));

        let second_and_third = advance(
            &on(false, true, true),
            "batter",
            PlateOutcome::Walk,
            0,
            options,
        );
        assert_eq!(second_and_third.runs_scored, 0);
        assert_eq!(second_and_third.bases.first.as_deref(), Some("batter"));
        assert_eq!(second_and_third.bases.second.as_deref(), Some("r2"));
        assert_eq!(second_and_third.bases.third.as_deref(), Some("r3"));
    }

    #[test]
    fn ball_in_play_out_holds_runners() {
        let bases = Bases {
            first: Some("r1".into()),
            second: None,
            third: Some("r3".into()),
        };
        let adv = advance(
            &bases,
            "batter",
            PlateOutcome::BipOut,
            0,
            AdvanceOptions {
                take_extra_base: true,
            },
        );
        assert_eq!(adv.outs_added, 1);
        assert_eq!(adv.runs_scored, 0);
        assert_eq!(adv.bases, bases);
    }

    #[test]
    fn extra_base_on_a_single_sends_the_runner_to_third() {
        let bases = Bases {
            first: Some("r1".into()),
            second: None,
            third: None,
        };
        let adv = advance(
            &bases,
            "batter",
            PlateOutcome::Single,
            0,
            AdvanceOptions {
                take_extra_base: true,
            },
        );
        assert_eq!(adv.bases.third.as_deref(), Some("r1"));
        assert_eq!(adv.bases.first.as_deref(), Some("batter"));
        assert!(adv.bases.second.is_none());
        assert!(adv
            .events
            .iter()
            .any(|event| matches!(event, BaserunningEvent::TookExtraBase { .. })));
    }

    #[test]
    fn home_run_with_the_bases_loaded_scores_four() {
        let bases = Bases {
            first: Some("r1".into()),
            second: Some("r2".into()),
            third: Some("r3".into()),
        };
        let adv = advance(
            &bases,
            "batter",
            PlateOutcome::HomeRun,
            2,
            AdvanceOptions {
                take_extra_base: false,
            },
        );
        assert_eq!(adv.runs_scored, 4);
        assert_eq!(adv.bases, Bases::empty());
    }

    #[test]
    fn intentional_walk_is_four_balls_and_only_when_called() {
        let input = sample_input(false);
        let mut called = input.clone();
        called.calls.intentional_walk = true;
        let mut sim = Sim::from_seed(7);
        let result = sim.resolve(&called);
        assert_eq!(result.outcome, PlateOutcome::IntentionalWalk);
        assert_eq!(result.pitches.len(), 4);
        assert!(result
            .pitches
            .iter()
            .all(|pitch| pitch.kind == PitchKind::Ball));
        assert_eq!(
            result.count,
            Count {
                balls: 4,
                strikes: 0
            }
        );

        let mut quiet = Sim::from_seed(7);
        let other = quiet.resolve(&input);
        assert_ne!(other.outcome, PlateOutcome::IntentionalWalk);
    }

    /// League-average plate appearances, empty bases. The band is the pitch half of 15 to 16 an inning.
    #[test]
    fn a_league_plate_appearance_is_told_in_about_three_and_a_half_pitches() {
        let mut input = sample_input(false);
        input.rates = league_line_hitter();
        input.pitcher = average_pitcher();
        let mut sim = Sim::from_seed(20_261_115);
        let sample = 20_000;
        let mut pitches = 0.0;
        for _ in 0..sample {
            let result = sim.resolve(&input);
            assert_legal_count(&result);
            pitches += result.pitches.len() as f64;
        }
        let mean = pitches / f64::from(sample);
        assert!(
            (3.55..=3.70).contains(&mean),
            "mean pitches {mean} over {sample} league plate appearances (seed 20261115)"
        );
    }

    #[test]
    fn bunt_without_a_call_does_not_happen() {
        let input = sample_input(false);
        let mut sim = Sim::from_seed(11);
        for _ in 0..200 {
            let result = sim.resolve(&input);
            assert!(!matches!(
                result.outcome,
                PlateOutcome::BuntOut | PlateOutcome::BuntSingle | PlateOutcome::BuntSacrifice
            ));
        }
    }

    trait Place {
        fn with_second(self, runner: &str) -> Self;
        fn with_third(self, runner: &str) -> Self;
    }

    impl Place for Bases {
        fn with_second(mut self, runner: &str) -> Self {
            self.second = Some(runner.to_string());
            self
        }

        fn with_third(mut self, runner: &str) -> Self {
            self.third = Some(runner.to_string());
            self
        }
    }

    fn on(first: bool, second: bool, third: bool) -> Bases {
        Bases {
            first: first.then(|| "r1".to_string()),
            second: second.then(|| "r2".to_string()),
            third: third.then(|| "r3".to_string()),
        }
    }

    fn out(
        outcome: PlateOutcome,
        bases: &Bases,
        outs: u8,
        options: OutAdvanceOptions,
    ) -> Advancement {
        advance_on_out(bases, "batter", outcome, outs, options)
    }

    fn rolled(score_from_third: bool, second_to_third: bool) -> OutAdvanceOptions {
        OutAdvanceOptions {
            score_from_third,
            second_to_third,
            infield_in: false,
        }
    }

    #[test]
    fn runner_constants_match_the_stated_defaults() {
        assert_eq!(GB_SCORE_FROM_THIRD, 0.50);
        assert_eq!(GB_SECOND_TO_THIRD, 0.50);
        assert_eq!(SF_RATE, 0.60);
        assert_eq!(FLY_SECOND_TO_THIRD, 0.20);
        assert_eq!(INFIELD_IN_SINGLE_SHIFT, 0.10);
        assert!((LEAGUE_GB + LEAGUE_FB + LEAGUE_LD - 1.0).abs() < 1e-12);
    }

    #[test]
    fn double_play_with_none_out_moves_the_other_runners_up_one() {
        let adv = out(
            PlateOutcome::GroundedIntoDoublePlay,
            &on(true, true, true),
            0,
            OutAdvanceOptions::default(),
        );
        assert_eq!(adv.outs_added, 2);
        assert_eq!(adv.runs_scored, 1);
        assert_eq!(adv.bases, on(false, false, false).with_third("r2"));
        assert!(adv.batter_completed);
        assert!(adv.events.contains(&BaserunningEvent::Scored {
            runner: "r3".into()
        }));
    }

    #[test]
    fn double_play_with_one_out_ends_the_inning_and_nobody_scores() {
        let adv = out(
            PlateOutcome::GroundedIntoDoublePlay,
            &on(true, false, true),
            1,
            OutAdvanceOptions::default(),
        );
        assert_eq!(adv.outs_added, 2);
        assert_eq!(adv.runs_scored, 0);
        assert!(adv.events.is_empty());
    }

    #[test]
    fn ground_out_forces_every_runner_up_with_the_bases_loaded() {
        let adv = out(
            PlateOutcome::GroundOut,
            &on(true, true, true),
            0,
            rolled(false, false),
        );
        assert_eq!(adv.outs_added, 1);
        assert_eq!(adv.runs_scored, 1);
        assert_eq!(
            adv.bases,
            on(false, true, true).with_second("r1").with_third("r2")
        );
    }

    #[test]
    fn ground_out_forces_the_runner_from_first_and_leaves_the_unforced_runner_on_third_to_the_roll()
    {
        let held = out(
            PlateOutcome::GroundOut,
            &on(true, false, true),
            0,
            rolled(false, false),
        );
        assert_eq!(held.runs_scored, 0);
        assert_eq!(held.bases, on(false, false, true).with_second("r1"));

        let scored = out(
            PlateOutcome::GroundOut,
            &on(true, false, true),
            1,
            rolled(true, false),
        );
        assert_eq!(scored.runs_scored, 1);
        assert_eq!(scored.bases, on(false, false, false).with_second("r1"));
    }

    #[test]
    fn ground_out_moves_an_unforced_runner_from_second_only_on_the_roll_and_only_to_an_open_base() {
        let moved = out(
            PlateOutcome::GroundOut,
            &on(false, true, false),
            0,
            rolled(false, true),
        );
        assert_eq!(moved.bases, on(false, false, false).with_third("r2"));
        assert_eq!(moved.runs_scored, 0);

        let stayed = out(
            PlateOutcome::GroundOut,
            &on(false, true, false),
            0,
            rolled(false, false),
        );
        assert_eq!(stayed.bases, on(false, true, false));

        let blocked = out(
            PlateOutcome::GroundOut,
            &on(false, true, true),
            0,
            rolled(false, true),
        );
        assert_eq!(blocked.bases, on(false, true, true));

        let behind_the_run = out(
            PlateOutcome::GroundOut,
            &on(false, true, true),
            0,
            rolled(true, true),
        );
        assert_eq!(behind_the_run.runs_scored, 1);
        assert_eq!(
            behind_the_run.bases,
            on(false, false, false).with_third("r2")
        );
    }

    #[test]
    fn sacrifice_fly_scores_the_runner_from_third_and_a_fly_out_holds_him() {
        let sac = out(
            PlateOutcome::SacrificeFly,
            &on(true, false, true),
            0,
            rolled(false, false),
        );
        assert_eq!(sac.outs_added, 1);
        assert_eq!(sac.runs_scored, 1);
        assert_eq!(sac.bases, on(true, false, false));

        let fly = out(
            PlateOutcome::FlyOut,
            &on(true, false, true),
            0,
            rolled(false, false),
        );
        assert_eq!(fly.runs_scored, 0);
        assert_eq!(fly.bases, on(true, false, true));
    }

    #[test]
    fn fly_out_moves_the_runner_from_second_on_the_roll() {
        let tagged = out(
            PlateOutcome::FlyOut,
            &on(false, true, false),
            1,
            rolled(false, true),
        );
        assert_eq!(tagged.bases, on(false, false, false).with_third("r2"));

        let sac = out(
            PlateOutcome::SacrificeFly,
            &on(false, true, true),
            0,
            rolled(false, true),
        );
        assert_eq!(sac.runs_scored, 1);
        assert_eq!(sac.bases, on(false, false, false).with_third("r2"));
    }

    #[test]
    fn line_out_moves_nobody() {
        let bases = on(true, true, true);
        let adv = out(PlateOutcome::LineOut, &bases, 0, rolled(true, true));
        assert_eq!(adv.outs_added, 1);
        assert_eq!(adv.runs_scored, 0);
        assert_eq!(adv.bases, bases);
    }

    #[test]
    fn with_two_outs_an_out_ends_the_inning_and_nobody_advances() {
        let bases = on(true, true, true);
        for outcome in [
            PlateOutcome::GroundOut,
            PlateOutcome::FlyOut,
            PlateOutcome::LineOut,
            PlateOutcome::SacrificeFly,
            PlateOutcome::GroundedIntoDoublePlay,
        ] {
            let adv = out(outcome, &bases, 2, rolled(true, true));
            assert_eq!(adv.outs_added, 1, "{outcome:?}");
            assert_eq!(adv.runs_scored, 0, "{outcome:?}");
            assert_eq!(adv.bases, bases, "{outcome:?}");
        }
    }

    #[test]
    fn infield_in_holds_the_runner_on_third_on_a_ground_out() {
        let options = OutAdvanceOptions {
            score_from_third: true,
            second_to_third: true,
            infield_in: true,
        };
        let held = out(PlateOutcome::GroundOut, &on(false, true, true), 0, options);
        assert_eq!(held.runs_scored, 0);
        assert_eq!(held.bases, on(false, true, true));

        let double_play = out(
            PlateOutcome::GroundedIntoDoublePlay,
            &on(true, true, true),
            0,
            options,
        );
        assert_eq!(double_play.runs_scored, 0);
        assert_eq!(double_play.bases, on(false, true, true));
    }

    #[test]
    fn infield_in_with_the_bases_loaded_gets_the_force_at_home() {
        let options = OutAdvanceOptions {
            infield_in: true,
            ..OutAdvanceOptions::default()
        };
        let adv = out(PlateOutcome::GroundOut, &on(true, true, true), 1, options);
        assert_eq!(adv.outs_added, 1);
        assert_eq!(adv.runs_scored, 0);
        assert_eq!(
            adv.bases,
            Bases {
                first: Some("batter".into()),
                second: Some("r1".into()),
                third: Some("r2".into()),
            }
        );
    }

    #[test]
    fn batted_ball_mix_is_log5_against_the_league() {
        let hitter = BattedBallRates {
            gb: 0.50,
            fb: 0.30,
            ld: 0.20,
        };
        let league = BattedBallRates::default();
        let even = batted_ball_mix(&hitter, &league);
        assert!((even.gb - hitter.gb).abs() < 1e-9);
        assert!((even.fb - hitter.fb).abs() < 1e-9);
        assert!((even.ld - hitter.ld).abs() < 1e-9);

        let sinkerballer = BattedBallRates {
            gb: 0.55,
            fb: 0.27,
            ld: 0.18,
        };
        let mix = batted_ball_mix(&hitter, &sinkerballer);
        assert!((mix.sum() - 1.0).abs() < 1e-9);
        assert!(mix.gb > hitter.gb);
        assert!(mix.fb < hitter.fb);
    }

    #[test]
    fn the_sim_never_draws_the_runner_holding_ball_in_play_out() {
        let mut input = sample_input(false);
        input.situation.bases = on(true, true, true);
        let mut sim = Sim::from_seed(17);
        for _ in 0..2_000 {
            let result = sim.resolve(&input);
            assert_ne!(result.outcome, PlateOutcome::BipOut);
        }
    }

    const LEAGUE_SPD: f64 = 4.5;

    fn rated(id: &str, steal_success: Option<f64>, spd: Option<f64>) -> RunnerRating {
        RunnerRating {
            id: id.into(),
            steal_success,
            spd,
        }
    }

    fn runner_on_first(rating: Option<RunnerRating>, league_spd: Option<f64>) -> PaInput {
        let mut input = sample_input(false);
        input.situation.bases.first = Some("r1".into());
        input.running = Running {
            runners: BaseRunners {
                first: rating,
                ..BaseRunners::default()
            },
            league_spd,
            ..Running::default()
        };
        input
    }

    /// Share of singles and doubles on which the runner from first took the extra base.
    fn extra_base_share(input: &PaInput, seed: u64) -> f64 {
        let mut sim = Sim::from_seed(seed);
        let mut chances = 0u32;
        let mut taken = 0u32;
        while chances < 4_000 {
            let result = sim.resolve(input);
            if !matches!(result.outcome, PlateOutcome::Single | PlateOutcome::Double) {
                continue;
            }
            chances += 1;
            let took = match result.outcome {
                PlateOutcome::Single => result
                    .baserunning
                    .iter()
                    .any(|event| matches!(event, BaserunningEvent::TookExtraBase { .. })),
                _ => result.baserunning.iter().any(
                    |event| matches!(event, BaserunningEvent::Scored { runner } if runner == "r1"),
                ),
            };
            if took {
                taken += 1;
            }
        }
        f64::from(taken) / f64::from(chances)
    }

    /// Stolen bases, caught stealings, and pickoffs over 4,000 steal calls.
    fn steal_tallies(input: &PaInput, seed: u64) -> (u32, u32, u32) {
        let mut called = input.clone();
        called.calls.steal = true;
        let mut sim = Sim::from_seed(seed);
        let mut stolen = 0u32;
        let mut caught = 0u32;
        let mut picked = 0u32;
        for _ in 0..4_000 {
            let result = sim.resolve(&called);
            if result
                .baserunning
                .iter()
                .any(|event| matches!(event, BaserunningEvent::PickedOff { .. }))
            {
                picked += 1;
            } else if result
                .baserunning
                .iter()
                .any(|event| matches!(event, BaserunningEvent::StolenBase { .. }))
            {
                stolen += 1;
            } else if result
                .baserunning
                .iter()
                .any(|event| matches!(event, BaserunningEvent::CaughtStealing { .. }))
            {
                caught += 1;
            }
        }
        (stolen, caught, picked)
    }

    /// Share of steal calls that were not pickoffs and ended in a stolen base.
    fn steal_share(input: &PaInput, seed: u64) -> f64 {
        let (stolen, caught, _) = steal_tallies(input, seed);
        stolen as f64 / (stolen + caught) as f64
    }

    fn pickoff_share(input: &PaInput, seed: u64) -> f64 {
        let (stolen, caught, picked) = steal_tallies(input, seed);
        picked as f64 / (stolen + caught + picked) as f64
    }

    #[test]
    fn extra_base_chance_scales_with_runner_speed_over_league_speed() {
        let fast = extra_base_chance(Some(8.0), Some(LEAGUE_SPD));
        let slow = extra_base_chance(Some(2.0), Some(LEAGUE_SPD));
        assert!((fast - EXTRA_BASE_RATE * 8.0 / LEAGUE_SPD).abs() < 1e-12);
        assert!((slow - EXTRA_BASE_RATE * 2.0 / LEAGUE_SPD).abs() < 1e-12);
        assert!(
            (extra_base_chance(Some(LEAGUE_SPD), Some(LEAGUE_SPD)) - EXTRA_BASE_RATE).abs() < 1e-12
        );
    }

    #[test]
    fn extra_base_chance_is_clamped() {
        assert_eq!(EXTRA_BASE_MIN, 0.05);
        assert_eq!(EXTRA_BASE_MAX, 0.60);
        assert_eq!(
            extra_base_chance(Some(15.0), Some(LEAGUE_SPD)),
            EXTRA_BASE_MAX
        );
        assert_eq!(
            extra_base_chance(Some(0.5), Some(LEAGUE_SPD)),
            EXTRA_BASE_MIN
        );
        assert_eq!(
            extra_base_chance(Some(0.0), Some(LEAGUE_SPD)),
            EXTRA_BASE_MIN
        );
    }

    #[test]
    fn extra_base_chance_without_both_speeds_is_the_constant() {
        assert_eq!(extra_base_chance(None, None), EXTRA_BASE_RATE);
        assert_eq!(extra_base_chance(Some(8.0), None), EXTRA_BASE_RATE);
        assert_eq!(extra_base_chance(None, Some(LEAGUE_SPD)), EXTRA_BASE_RATE);
    }

    #[test]
    fn steal_success_is_the_runner_rating_or_the_constant() {
        assert_eq!(steal_success_rate(Some(0.9)), 0.9);
        assert_eq!(steal_success_rate(None), STEAL_SUCCESS_RATE);
    }

    #[test]
    fn no_catcher_data_and_a_selective_attempt_rate_leave_the_card_rate() {
        assert_eq!(adjusted_steal_success(Some(0.9), None, None), 0.9);
        assert_eq!(adjusted_steal_success(Some(0.9), None, Some(0.11)), 0.9);
        assert_eq!(
            adjusted_steal_success(None, None, Some(SELECTIVE_STEAL_ATTEMPT_RATE)),
            STEAL_SUCCESS_RATE
        );
        assert_eq!(SELECTIVE_STEAL_ATTEMPT_RATE, 0.11);
    }

    #[test]
    fn each_base_has_its_own_mlb_attempt_rate() {
        assert_eq!(SELECTIVE_SECOND_STEAL_ATTEMPT_RATE, 4081.0 / 42851.0);
        assert_eq!(SELECTIVE_THIRD_STEAL_ATTEMPT_RATE, 497.0 / 42851.0);
    }

    fn club_rates(second: Option<f64>, third: Option<f64>) -> Running {
        Running {
            second_steal_attempt_rate: second,
            third_steal_attempt_rate: third,
            ..Running::default()
        }
    }

    #[test]
    fn a_club_at_or_under_a_bases_mlb_rate_keeps_the_card_rate_there() {
        let running = club_rates(
            Some(SELECTIVE_SECOND_STEAL_ATTEMPT_RATE),
            Some(SELECTIVE_THIRD_STEAL_ATTEMPT_RATE / 2.0),
        );
        assert_eq!(
            base_steal_success(Some(0.8), &running, StealTarget::Second),
            0.8
        );
        assert_eq!(
            base_steal_success(Some(0.8), &running, StealTarget::Third),
            0.8
        );
    }

    #[test]
    fn a_club_over_the_line_at_third_pays_only_at_third() {
        let running = club_rates(
            Some(SELECTIVE_SECOND_STEAL_ATTEMPT_RATE),
            Some(SELECTIVE_THIRD_STEAL_ATTEMPT_RATE * 2.0),
        );
        // Half the tries are the selective ones at the card rate; the other half are worth half.
        let third = base_steal_success(Some(0.8), &running, StealTarget::Third);
        assert!((third - 0.8 * 0.75).abs() < 1e-12, "third {third}");
        assert_eq!(
            base_steal_success(Some(0.8), &running, StealTarget::Second),
            0.8
        );
    }

    #[test]
    fn the_catcher_moves_a_club_rate_the_same_way_he_moves_the_league_rate() {
        let mut running = club_rates(Some(SELECTIVE_SECOND_STEAL_ATTEMPT_RATE), None);
        running.catcher_cs = Some(0.30);
        assert_eq!(
            base_steal_success(Some(0.8), &running, StealTarget::Second),
            adjusted_steal_success(Some(0.8), Some(0.30), None)
        );
    }

    #[test]
    fn without_a_club_rate_a_base_uses_the_league_season_rate() {
        let mut running = club_rates(Some(SELECTIVE_SECOND_STEAL_ATTEMPT_RATE), None);
        running.steal_attempt_rate = Some(0.30);
        assert_eq!(
            base_steal_success(Some(0.8), &running, StealTarget::Third),
            adjusted_steal_success(Some(0.8), None, Some(0.30))
        );
        assert_eq!(
            base_steal_success(Some(0.8), &running, StealTarget::Second),
            0.8
        );
    }

    #[test]
    fn club_rates_must_be_numbers_of_at_least_zero() {
        let bases = Bases::default();
        assert!(club_rates(Some(-0.1), None).check(&bases).is_err());
        assert!(club_rates(None, Some(f64::NAN)).check(&bases).is_err());
        assert!(club_rates(Some(0.2), Some(0.0)).check(&bases).is_ok());
    }

    #[test]
    fn a_club_that_runs_on_third_four_times_as_often_as_mlb_is_safe_less_often() {
        let mut selective = sample_input(false);
        selective.situation.bases.second = Some("r2".into());
        selective.running.runners.second = Some(rated("r2", Some(0.8), None));
        selective.running.third_steal_attempt_rate = Some(SELECTIVE_THIRD_STEAL_ATTEMPT_RATE);
        let mut wild = selective.clone();
        wild.running.third_steal_attempt_rate = Some(SELECTIVE_THIRD_STEAL_ATTEMPT_RATE * 4.0);
        let selective_share = steal_share(&selective, 43);
        let wild_share = steal_share(&wild, 43);
        // Four times the line: a quarter of tries at the card rate, the rest at half. 0.8 * 0.625 = 0.5.
        assert!(
            (selective_share - 0.8).abs() < 0.03,
            "selective {selective_share}"
        );
        assert!((wild_share - 0.5).abs() < 0.03, "wild {wild_share}");
    }

    #[test]
    fn a_high_cs_catcher_throws_out_more_runners_than_a_low_cs_catcher() {
        let mut high = runner_on_first(Some(rated("r1", Some(0.75), None)), None);
        high.running.catcher_cs = Some(0.40);
        high.running.steal_attempt_rate = Some(SELECTIVE_STEAL_ATTEMPT_RATE);
        let mut low = high.clone();
        low.running.catcher_cs = Some(0.05);
        let mut none = high.clone();
        none.running.catcher_cs = None;
        let high_share = steal_share(&high, 41);
        let low_share = steal_share(&low, 41);
        let none_share = steal_share(&none, 41);
        assert!(
            high_share < none_share,
            "high {high_share} none {none_share}"
        );
        assert!(low_share > none_share, "low {low_share} none {none_share}");
        assert!(
            (none_share - 0.75).abs() < 0.03,
            "no catcher data {none_share}"
        );
    }

    #[test]
    fn an_attempt_rate_well_above_11_percent_succeeds_less_often() {
        let mut selective = runner_on_first(Some(rated("r1", Some(0.75), None)), None);
        selective.running.steal_attempt_rate = Some(SELECTIVE_STEAL_ATTEMPT_RATE);
        let mut wild = selective.clone();
        wild.running.steal_attempt_rate = Some(0.40);
        let selective_share = steal_share(&selective, 44);
        let wild_share = steal_share(&wild, 44);
        assert!(
            (selective_share - 0.75).abs() < 0.03,
            "near 11% {selective_share}"
        );
        assert!(
            wild_share < selective_share - 0.10,
            "wild {wild_share} selective {selective_share}"
        );
        let expected = adjusted_steal_success(Some(0.75), None, Some(0.40));
        assert!(
            (wild_share - expected).abs() < 0.03,
            "wild {wild_share} expected {expected}"
        );
    }

    #[test]
    fn a_steal_try_is_picked_off_more_often_than_a_runner_who_stays() {
        let going = runner_on_first(Some(rated("r1", Some(0.75), None)), None);
        let mut staying = going.clone();
        staying.calls.steal = false;
        let going_share = pickoff_share(&going, 45);
        let (_, _, stayed) = {
            let mut sim = Sim::from_seed(45);
            let mut picked = 0u32;
            for _ in 0..4_000 {
                if sim
                    .resolve(&staying)
                    .baserunning
                    .iter()
                    .any(|event| matches!(event, BaserunningEvent::PickedOff { .. }))
                {
                    picked += 1;
                }
            }
            (0, 0, picked)
        };
        assert!(
            (going_share - PICKOFF_ON_STEAL).abs() < 0.02,
            "going {going_share}"
        );
        assert_eq!(stayed, 0, "a runner who is not going is not picked off");
        assert!(going_share > 0.0);
    }

    #[test]
    fn a_successful_steal_of_second_can_wait_before_the_batter() {
        let mut input = runner_on_first(Some(rated("r1", Some(1.0), None)), None);
        input.calls.steal = true;
        input.running.hold_second_steal = true;
        let mut waited = false;
        for seed in 0..40 {
            let result = Sim::from_seed(seed).resolve(&input);
            if result
                .baserunning
                .iter()
                .any(|event| matches!(event, BaserunningEvent::PickedOff { .. }))
            {
                assert!(!result.held_for_second_steal);
                continue;
            }
            assert!(result.held_for_second_steal);
            assert!(!result.batter_completed);
            assert!(result.pitches.is_empty());
            assert_eq!(result.change.bases.second.as_deref(), Some("r1"));
            assert!(result.change.bases.third.is_none());
            assert_eq!(result.change.outs_added, 0);
            waited = true;
            break;
        }
        assert!(waited, "a certain steal should hold for third");
    }

    #[test]
    fn a_caught_steal_does_not_wait_for_third() {
        let mut input = runner_on_first(Some(rated("r1", Some(0.0), None)), None);
        input.calls.steal = true;
        input.running.hold_second_steal = true;
        input.rates = certain("k");
        let mut caught = false;
        for seed in 0..40 {
            let result = Sim::from_seed(seed).resolve(&input);
            if result
                .baserunning
                .iter()
                .any(|event| matches!(event, BaserunningEvent::PickedOff { .. }))
            {
                assert!(result.baserunning_only);
                assert!(!result.held_for_second_steal);
                assert!(!result.batter_completed);
                assert!(result.pitches.is_empty());
                continue;
            }
            assert!(!result.held_for_second_steal);
            assert!(result.baserunning_only);
            assert!(!result.batter_completed);
            assert!(result.pitches.is_empty());
            assert_eq!(result.outcome, PlateOutcome::CaughtStealing);
            assert!(result.change.bases.first.is_none());
            assert!(result.change.bases.second.is_none());
            assert_eq!(result.change.outs_added, 1);
            caught = true;
            break;
        }
        assert!(caught, "a failed steal stops before the batter");
    }

    #[test]
    fn a_steal_of_third_stops_before_the_batter() {
        let mut input = sample_input(false);
        input.situation.bases.second = Some("r2".into());
        input.running.runners.second = Some(rated("r2", Some(1.0), None));
        input.calls.steal = true;
        input.rates = certain("k");
        let mut stolen = false;
        for seed in 0..40 {
            let result = Sim::from_seed(seed).resolve(&input);
            if result
                .baserunning
                .iter()
                .any(|event| matches!(event, BaserunningEvent::PickedOff { .. }))
            {
                assert!(result.baserunning_only);
                assert!(!result.batter_completed);
                continue;
            }
            assert!(result.baserunning_only);
            assert!(!result.held_for_second_steal);
            assert!(!result.batter_completed);
            assert!(result.pitches.is_empty());
            assert_eq!(result.outcome, PlateOutcome::HeldSteal);
            assert_eq!(result.change.bases.third.as_deref(), Some("r2"));
            assert_eq!(result.change.outs_added, 0);
            stolen = true;
            break;
        }
        assert!(stolen, "a stolen third is its own play");
    }

    #[test]
    fn a_pickoff_with_outs_left_does_not_resolve_the_batter() {
        let mut input = runner_on_first(Some(rated("r1", Some(1.0), None)), None);
        input.calls.steal = true;
        input.rates = certain("single");
        let mut picked = false;
        for seed in 0..80 {
            let result = Sim::from_seed(seed).resolve(&input);
            if !result
                .baserunning
                .iter()
                .any(|event| matches!(event, BaserunningEvent::PickedOff { .. }))
            {
                continue;
            }
            assert!(result.baserunning_only);
            assert!(!result.held_for_second_steal);
            assert!(!result.batter_completed);
            assert!(result.pitches.is_empty());
            assert_eq!(result.outcome, PlateOutcome::PickedOff);
            assert_eq!(result.change.outs_added, 1);
            assert_ne!(result.outcome, PlateOutcome::Single);
            picked = true;
            break;
        }
        assert!(picked, "a steal try is picked off some of the time");
    }

    #[test]
    fn a_fast_runner_takes_the_extra_base_more_than_a_slow_one() {
        let fast = runner_on_first(Some(rated("r1", None, Some(8.0))), Some(LEAGUE_SPD));
        let slow = runner_on_first(Some(rated("r1", None, Some(2.0))), Some(LEAGUE_SPD));
        let fast_share = extra_base_share(&fast, 31);
        let slow_share = extra_base_share(&slow, 31);
        assert!(
            (fast_share - EXTRA_BASE_RATE * 8.0 / LEAGUE_SPD).abs() < 0.03,
            "fast {fast_share}"
        );
        assert!(
            (slow_share - EXTRA_BASE_RATE * 2.0 / LEAGUE_SPD).abs() < 0.03,
            "slow {slow_share}"
        );
    }

    #[test]
    fn a_runner_without_ratings_takes_the_extra_base_at_the_constant() {
        let unrated = runner_on_first(None, Some(LEAGUE_SPD));
        let share = extra_base_share(&unrated, 32);
        assert!((share - EXTRA_BASE_RATE).abs() < 0.03, "unrated {share}");
    }

    #[test]
    fn a_rating_for_someone_else_does_not_reach_the_runner() {
        let other = runner_on_first(None, Some(LEAGUE_SPD));
        let mut misplaced = other.clone();
        misplaced.running.runners.second = Some(rated("r1-elsewhere", Some(0.0), Some(20.0)));
        assert_eq!(
            extra_base_share(&other, 33),
            extra_base_share(&misplaced, 33)
        );
    }

    #[test]
    fn a_steal_succeeds_at_the_runner_rating() {
        let burner = runner_on_first(Some(rated("r1", Some(0.92), None)), None);
        let catcher = runner_on_first(Some(rated("r1", Some(0.40), None)), None);
        assert!((steal_share(&burner, 41) - 0.92).abs() < 0.03);
        assert!((steal_share(&catcher, 41) - 0.40).abs() < 0.03);
    }

    #[test]
    fn a_steal_without_a_rating_succeeds_at_the_constant() {
        let unrated = runner_on_first(None, None);
        assert!((steal_share(&unrated, 42) - STEAL_SUCCESS_RATE).abs() < 0.03);
    }

    #[test]
    fn the_runner_stealing_third_uses_his_own_rating() {
        let mut input = sample_input(false);
        input.situation.bases.first = Some("r1".into());
        input.situation.bases.second = Some("r2".into());
        input.running.runners.first = Some(rated("r1", Some(0.0), None));
        input.running.runners.second = Some(rated("r2", Some(1.0), None));
        input.calls.steal = true;
        let mut sim = Sim::from_seed(43);
        let mut stolen = 0;
        for _ in 0..80 {
            let result = sim.resolve(&input);
            assert_eq!(result.call_note, None);
            if result
                .baserunning
                .iter()
                .any(|event| matches!(event, BaserunningEvent::PickedOff { runner, .. } if runner == "r2"))
            {
                continue;
            }
            assert!(result.baserunning.contains(&BaserunningEvent::StolenBase {
                runner: "r2".into(),
                to: Base::Third,
            }));
            stolen += 1;
        }
        assert!(stolen > 0, "the runner on second steals third");
    }

    fn certain(which: &str) -> HitterRates {
        let mut rates = HitterRates {
            k: 0.0,
            bb: 0.0,
            hbp: 0.0,
            single: 0.0,
            double: 0.0,
            triple: 0.0,
            hr: 0.0,
            bip_out: 0.0,
        };
        match which {
            "k" => rates.k = 1.0,
            "single" => rates.single = 1.0,
            _ => rates.bip_out = 1.0,
        }
        rates
    }

    #[test]
    fn a_certain_steal_is_a_stolen_base_and_not_a_call_note() {
        let mut input = runner_on_first(Some(rated("r1", Some(1.0), None)), None);
        input.calls.steal = true;
        let mut stolen = false;
        for seed in 0..40 {
            let result = Sim::from_seed(seed).resolve(&input);
            if result
                .baserunning
                .iter()
                .any(|event| matches!(event, BaserunningEvent::PickedOff { .. }))
            {
                continue;
            }
            assert!(result.baserunning.iter().any(|event| matches!(
                event,
                BaserunningEvent::StolenBase { runner, to: Base::Second } if runner == "r1"
            )));
            assert_eq!(result.call_note, None);
            stolen = true;
            break;
        }
        assert!(stolen);
    }

    #[test]
    fn a_failed_steal_with_two_outs_ends_the_plate_appearance() {
        let mut input = runner_on_first(Some(rated("r1", Some(0.0), None)), None);
        input.calls.steal = true;
        input.situation.outs = 2;
        let mut ended = false;
        for seed in 0..40 {
            let result = Sim::from_seed(seed).resolve(&input);
            if result.outcome == PlateOutcome::PickedOff {
                assert!(!result.batter_completed);
                continue;
            }
            assert_eq!(result.outcome, PlateOutcome::CaughtStealing);
            assert!(!result.batter_completed);
            assert!(result.baserunning.iter().any(|event| matches!(
                event,
                BaserunningEvent::CaughtStealing { runner, at: Base::Second } if runner == "r1"
            )));
            assert_eq!(result.call_note, None);
            ended = true;
            break;
        }
        assert!(ended);
    }

    #[test]
    fn a_steal_with_no_open_base_is_held() {
        let mut input = sample_input(false);
        input.situation.bases = on(true, true, true);
        input.calls.steal = true;
        let result = Sim::from_seed(1).resolve(&input);
        assert!(result.baserunning.iter().all(|event| !matches!(
            event,
            BaserunningEvent::StolenBase { .. }
                | BaserunningEvent::CaughtStealing { .. }
                | BaserunningEvent::PickedOff { .. }
        )));
        assert_eq!(result.call_note, Some(CallNote::StealHeld));
    }

    fn checked(
        first: Option<(&str, f64)>,
        second: Option<(&str, f64)>,
        third: Option<(&str, f64)>,
        targets: &[StealTarget],
    ) -> PaInput {
        let mut input = sample_input(false);
        input.calls.steal = true;
        input.rates = certain("k");
        input.running.hold_second_steal = true;
        input.running.steal_targets = targets.to_vec();
        input.running.steal_attempt_rate = Some(SELECTIVE_STEAL_ATTEMPT_RATE);
        let place = |id: &str, rate: f64| rated(id, Some(rate), Some(8.0));
        if let Some((id, rate)) = first {
            input.situation.bases.first = Some(id.into());
            input.running.runners.first = Some(place(id, rate));
        }
        if let Some((id, rate)) = second {
            input.situation.bases.second = Some(id.into());
            input.running.runners.second = Some(place(id, rate));
        }
        if let Some((id, rate)) = third {
            input.situation.bases.third = Some(id.into());
            input.running.runners.third = Some(place(id, rate));
        }
        input
    }

    fn event_runner(event: &BaserunningEvent) -> &str {
        match event {
            BaserunningEvent::Scored { runner }
            | BaserunningEvent::TookExtraBase { runner, .. }
            | BaserunningEvent::StolenBase { runner, .. }
            | BaserunningEvent::CaughtStealing { runner, .. }
            | BaserunningEvent::PickedOff { runner, .. } => runner,
        }
    }

    fn assert_checked_play(result: &PaResult) {
        assert!(result.baserunning_only, "{result:?}");
        assert!(!result.held_for_second_steal, "{result:?}");
        assert!(!result.batter_completed, "{result:?}");
        assert!(result.pitches.is_empty(), "{result:?}");
        assert!(result.dice.is_none());
        assert_eq!(result.count, Count::default());
        assert_eq!(result.call_note, None);
        assert!(result.change.outs_added <= 3, "{result:?}");
        assert_ne!(result.outcome, PlateOutcome::Strikeout);
    }

    #[test]
    fn home_steal_success_rate_is_the_historical_line() {
        assert_eq!(864 + 2364, 3228);
        assert!((HOME_STEAL_SUCCESS_RATE - 864.0 / 3228.0).abs() < 1e-12);
        assert!(HOME_STEAL_SUCCESS_RATE < STEAL_SUCCESS_RATE);
        assert!(HOME_STEAL_SUCCESS_RATE < 0.67);
    }

    #[test]
    fn a_steal_into_an_occupied_base_is_not_a_legal_set() {
        let first_and_second = on(true, true, false);
        let err = validate_steal_targets(&[StealTarget::Second], &first_and_second).unwrap_err();
        assert!(err.contains("occupied"), "{err}");
        assert!(validate_steal_targets(
            &[StealTarget::Third, StealTarget::Second],
            &first_and_second
        )
        .is_ok());
        let loaded = on(true, true, true);
        assert!(validate_steal_targets(&[StealTarget::Third], &loaded).is_err());
        assert!(validate_steal_targets(
            &[StealTarget::Home, StealTarget::Third, StealTarget::Second],
            &loaded
        )
        .is_ok());
        assert!(validate_steal_targets(&[StealTarget::Home], &on(false, false, false)).is_err());
        assert!(validate_steal_targets(
            &[StealTarget::Home, StealTarget::Home],
            &on(false, false, true)
        )
        .is_err());
        assert!(validate_steal_targets(&[], &loaded).is_ok());
        assert!(validate_steal_targets(
            &[StealTarget::Home, StealTarget::Second],
            &on(true, false, true)
        )
        .is_ok());
    }

    #[test]
    fn a_checked_steal_of_second_does_not_offer_third() {
        let input = checked(Some(("r1", 1.0)), None, None, &[StealTarget::Second]);
        let mut stole = false;
        for seed in 0..40 {
            let result = Sim::from_seed(seed).resolve(&input);
            assert_checked_play(&result);
            if result
                .baserunning
                .iter()
                .any(|event| matches!(event, BaserunningEvent::PickedOff { .. }))
            {
                continue;
            }
            assert!(result.baserunning.iter().any(|event| matches!(
                event,
                BaserunningEvent::StolenBase { runner, to: Base::Second } if runner == "r1"
            )));
            assert_eq!(result.change.bases.second.as_deref(), Some("r1"));
            assert_eq!(result.outcome, PlateOutcome::HeldSteal);
            stole = true;
            break;
        }
        assert!(stole, "a certain checked steal of second should be safe");
    }

    #[test]
    fn a_steal_of_home_is_the_historical_rate_after_the_pickoff() {
        let input = checked(None, None, Some(("r3", 0.99)), &[StealTarget::Home]);
        let (stolen, caught, picked) = steal_tallies(&input, 41);
        let tried = stolen + caught + picked;
        assert_eq!(tried, 4_000);
        let safe = f64::from(stolen) / f64::from(stolen + caught);
        let pickoffs = f64::from(picked) / f64::from(tried);
        assert!(
            (safe - HOME_STEAL_SUCCESS_RATE).abs() < 0.03,
            "safe {safe}, historical {HOME_STEAL_SUCCESS_RATE}"
        );
        assert!(
            (pickoffs - PICKOFF_ON_STEAL).abs() < 0.02,
            "pickoffs {pickoffs}"
        );
        assert!(
            safe < 0.45,
            "the card rate must not be the home draw, safe {safe}"
        );
    }

    #[test]
    fn a_steal_of_home_ignores_the_card_the_catcher_and_the_attempt_rate() {
        let mut burner = checked(None, None, Some(("r3", 0.99)), &[StealTarget::Home]);
        burner.running.catcher_cs = Some(0.05);
        burner.running.steal_attempt_rate = Some(0.40);
        let mut station = checked(None, None, Some(("r3", 0.01)), &[StealTarget::Home]);
        station.running.catcher_cs = Some(0.50);
        station.running.steal_attempt_rate = Some(SELECTIVE_STEAL_ATTEMPT_RATE);
        for seed in 0..80 {
            let left = Sim::from_seed(seed).resolve(&burner);
            let right = Sim::from_seed(seed).resolve(&station);
            assert_eq!(left.baserunning, right.baserunning, "seed {seed}");
            assert_eq!(left.change.runs_scored, right.change.runs_scored);
            assert_eq!(left.outcome, right.outcome);
        }
    }

    #[test]
    fn a_steal_of_home_scores_and_a_caught_one_does_not() {
        let input = checked(None, None, Some(("r3", 0.99)), &[StealTarget::Home]);
        let mut safe = false;
        let mut out = false;
        for seed in 0..80 {
            let result = Sim::from_seed(seed).resolve(&input);
            assert_checked_play(&result);
            assert!(result.change.bases.third.is_none(), "{result:?}");
            let scored = result.baserunning.iter().any(
                |event| matches!(event, BaserunningEvent::Scored { runner } if runner == "r3"),
            );
            let stole = result.baserunning.iter().any(|event| {
                matches!(
                    event,
                    BaserunningEvent::StolenBase { runner, to: Base::Home } if runner == "r3"
                )
            });
            if stole {
                assert!(scored, "{result:?}");
                assert_eq!(result.change.runs_scored, 1);
                assert_eq!(result.change.outs_added, 0);
                assert_eq!(result.outcome, PlateOutcome::HeldSteal);
                safe = true;
            } else {
                assert!(!scored, "{result:?}");
                assert_eq!(result.change.runs_scored, 0);
                assert_eq!(result.change.outs_added, 1);
                assert!(matches!(
                    result.outcome,
                    PlateOutcome::CaughtStealing | PlateOutcome::PickedOff
                ));
                out = true;
            }
        }
        assert!(safe, "a steal of home is safe some of the time");
        assert!(out, "a steal of home is out most of the time");
    }

    #[test]
    fn a_double_steal_does_not_raise_the_steal_of_home() {
        let alone = checked(
            Some(("r1", 0.0)),
            None,
            Some(("r3", 0.99)),
            &[StealTarget::Home],
        );
        let mut both = alone.clone();
        both.running.steal_targets = vec![StealTarget::Home, StealTarget::Second];
        let mut saw_safe = false;
        let mut saw_out = false;
        for seed in 0..120 {
            let left = Sim::from_seed(seed).resolve(&alone);
            let right = Sim::from_seed(seed).resolve(&both);
            assert_checked_play(&right);
            let home = |result: &PaResult| {
                result
                    .baserunning
                    .iter()
                    .filter(|event| event_runner(event) == "r3")
                    .cloned()
                    .collect::<Vec<_>>()
            };
            assert_eq!(home(&left), home(&right), "seed {seed}");
            let home_safe = home(&right)
                .iter()
                .any(|event| matches!(event, BaserunningEvent::StolenBase { to: Base::Home, .. }));
            if home_safe {
                assert_eq!(right.change.runs_scored, 1);
                assert!(right.change.bases.first.is_none(), "{right:?}");
                assert!(right.baserunning.iter().any(|event| matches!(
                    event,
                    BaserunningEvent::CaughtStealing { runner, at: Base::Second }
                        | BaserunningEvent::PickedOff { runner, at: Base::Second }
                    if runner == "r1"
                )));
                saw_safe = true;
            } else {
                assert_eq!(right.change.runs_scored, 0);
                assert!(right.change.bases.first.is_none(), "{right:?}");
                assert!(right.baserunning.iter().any(|event| matches!(
                    event,
                    BaserunningEvent::CaughtStealing { runner, at: Base::Second }
                        | BaserunningEvent::PickedOff { runner, at: Base::Second }
                    if runner == "r1"
                )));
                saw_out = true;
            }
        }
        assert!(saw_safe && saw_out);
    }

    #[test]
    fn when_the_lead_runner_is_caught_the_trail_runner_still_goes() {
        let input = checked(
            Some(("r1", 1.0)),
            Some(("r2", 0.0)),
            None,
            &[StealTarget::Third, StealTarget::Second],
        );
        let mut trail_safe = false;
        for seed in 0..40 {
            let result = Sim::from_seed(seed).resolve(&input);
            assert_checked_play(&result);
            assert!(result.baserunning.iter().any(|event| {
                matches!(
                    event,
                    BaserunningEvent::CaughtStealing { runner, at: Base::Third }
                        | BaserunningEvent::PickedOff { runner, at: Base::Third }
                    if runner == "r2"
                )
            }));
            let trail_picked = result.baserunning.iter().any(|event| {
                matches!(event, BaserunningEvent::PickedOff { runner, .. } if runner == "r1")
            });
            if trail_picked {
                assert_eq!(result.change.outs_added, 2, "{result:?}");
                continue;
            }
            assert!(
                result.baserunning.iter().any(|event| matches!(
                    event,
                    BaserunningEvent::StolenBase { runner, to: Base::Second } if runner == "r1"
                )),
                "the trail runner still steals after the lead is out: {result:?}"
            );
            assert_eq!(result.change.outs_added, 1, "{result:?}");
            assert_eq!(result.change.bases.second.as_deref(), Some("r1"));
            assert!(result.change.bases.first.is_none());
            assert!(result.change.bases.third.is_none());
            trail_safe = true;
        }
        assert!(
            trail_safe,
            "a certain trail runner is safe once the pickoff misses"
        );
    }

    #[test]
    fn a_trail_runner_still_rolls_when_the_lead_is_out() {
        let input = checked(
            Some(("r1", 0.0)),
            Some(("r2", 1.0)),
            None,
            &[StealTarget::Third, StealTarget::Second],
        );
        let mut lead_safe = false;
        let mut lead_out = false;
        for seed in 0..60 {
            let result = Sim::from_seed(seed).resolve(&input);
            assert_checked_play(&result);
            let lead_stolen = result.baserunning.iter().any(|event| {
                matches!(
                    event,
                    BaserunningEvent::StolenBase { runner, to: Base::Third } if runner == "r2"
                )
            });
            assert!(result.change.bases.first.is_none(), "{result:?}");
            assert!(result.baserunning.iter().any(|event| matches!(
                event,
                BaserunningEvent::CaughtStealing { runner, at: Base::Second }
                    | BaserunningEvent::PickedOff { runner, at: Base::Second }
                if runner == "r1"
            )));
            if lead_stolen {
                assert_eq!(result.change.bases.third.as_deref(), Some("r2"));
                assert_eq!(result.change.outs_added, 1);
                lead_safe = true;
            } else {
                assert_eq!(result.change.outs_added, 2, "{result:?}");
                lead_out = true;
            }
        }
        assert!(
            lead_safe,
            "the lead runner at 1.0 is safe once the pickoff misses"
        );
        assert!(lead_out, "the lead runner is picked off some of the time");
    }

    #[test]
    fn two_safe_runners_are_two_stolen_bases_and_no_out() {
        let input = checked(
            Some(("r1", 1.0)),
            Some(("r2", 1.0)),
            None,
            &[StealTarget::Second, StealTarget::Third],
        );
        let mut clean = false;
        for seed in 0..40 {
            let result = Sim::from_seed(seed).resolve(&input);
            assert_checked_play(&result);
            if result.baserunning.iter().any(|event| {
                matches!(
                    event,
                    BaserunningEvent::PickedOff { .. } | BaserunningEvent::CaughtStealing { .. }
                )
            }) {
                continue;
            }
            assert_eq!(result.outcome, PlateOutcome::HeldSteal);
            assert_eq!(result.change.outs_added, 0);
            assert_eq!(result.change.runs_scored, 0);
            assert_eq!(result.change.bases.second.as_deref(), Some("r1"));
            assert_eq!(result.change.bases.third.as_deref(), Some("r2"));
            assert!(result.change.bases.first.is_none());
            let runners: Vec<&str> = result.baserunning.iter().map(event_runner).collect();
            assert_eq!(runners, vec!["r2", "r1"], "lead runner first: {result:?}");
            clean = true;
            break;
        }
        assert!(
            clean,
            "two certain runners are both safe when neither is picked off"
        );
    }

    #[test]
    fn bases_loaded_keep_going_after_the_first_out() {
        let input = checked(
            Some(("r1", 1.0)),
            Some(("r2", 0.0)),
            Some(("r3", 0.99)),
            &[StealTarget::Home, StealTarget::Third, StealTarget::Second],
        );
        let mut home_safe = false;
        let mut home_out = false;
        for seed in 0..120 {
            let result = Sim::from_seed(seed).resolve(&input);
            assert_checked_play(&result);
            let stole_home = result.baserunning.iter().any(|event| {
                matches!(
                    event,
                    BaserunningEvent::StolenBase { runner, to: Base::Home } if runner == "r3"
                )
            });
            assert!(result.baserunning.iter().any(|event| matches!(
                event,
                BaserunningEvent::CaughtStealing { runner, at: Base::Third }
                    | BaserunningEvent::PickedOff { runner, at: Base::Third }
                if runner == "r2"
            )));
            let trail_picked = result.baserunning.iter().any(|event| {
                matches!(event, BaserunningEvent::PickedOff { runner, .. } if runner == "r1")
            });
            if !trail_picked {
                assert!(result.baserunning.iter().any(|event| matches!(
                    event,
                    BaserunningEvent::StolenBase { runner, to: Base::Second } if runner == "r1"
                )));
                assert_eq!(result.change.bases.second.as_deref(), Some("r1"));
            }
            assert!(result.change.bases.first.is_none(), "{result:?}");
            if stole_home {
                assert_eq!(result.change.runs_scored, 1);
                home_safe = true;
            } else {
                assert_eq!(result.change.runs_scored, 0);
                home_out = true;
            }
        }
        assert!(home_safe && home_out);
    }

    fn trail_safe_share(input: &PaInput) -> f64 {
        let mut safe = 0u32;
        let mut tried = 0u32;
        for seed in 0..4_000 {
            let result = Sim::from_seed(seed).resolve(input);
            let lead_safe = result.baserunning.iter().any(|event| {
                matches!(
                    event,
                    BaserunningEvent::StolenBase { runner, to: Base::Third } if runner == "r2"
                )
            });
            if !lead_safe {
                continue;
            }
            let picked = result.baserunning.iter().any(|event| {
                matches!(
                    event,
                    BaserunningEvent::PickedOff { runner, .. } if runner == "r1"
                )
            });
            if picked {
                continue;
            }
            tried += 1;
            if result.baserunning.iter().any(|event| {
                matches!(
                    event,
                    BaserunningEvent::StolenBase { runner, to: Base::Second } if runner == "r1"
                )
            }) {
                safe += 1;
            }
        }
        assert!(tried > 500, "the lead runner was rarely safe: {tried}");
        f64::from(safe) / f64::from(tried)
    }

    #[test]
    fn the_trail_runner_on_a_double_steal_uses_his_own_card_rate() {
        let mut wild = checked(
            Some(("r1", 0.50)),
            Some(("r2", 1.0)),
            None,
            &[StealTarget::Third, StealTarget::Second],
        );
        wild.running.steal_attempt_rate = Some(0.40);
        let mut selective = wild.clone();
        selective.running.steal_attempt_rate = Some(SELECTIVE_STEAL_ATTEMPT_RATE);
        let wild_share = trail_safe_share(&wild);
        let selective_share = trail_safe_share(&selective);
        let expected = adjusted_steal_success(Some(0.50), None, Some(0.40));
        assert!(
            (wild_share - expected).abs() < 0.03,
            "wild {wild_share}, expected {expected}"
        );
        assert!(
            (selective_share - 0.50).abs() < 0.03,
            "selective {selective_share}"
        );
        assert!(
            selective_share > wild_share + 0.08,
            "selective {selective_share}, wild {wild_share}"
        );
    }

    #[test]
    fn a_hit_and_run_hit_succeeds_and_a_strikeout_fails() {
        let mut hit = runner_on_first(Some(rated("r1", None, None)), None);
        hit.calls.hit_and_run = true;
        hit.rates = certain("single");
        let succeeded = Sim::from_seed(1).resolve(&hit);
        assert_eq!(succeeded.outcome, PlateOutcome::Single);
        assert_eq!(succeeded.call_note, Some(CallNote::HitAndRunSucceeded));
        assert!(succeeded.baserunning.iter().any(|event| matches!(
            event,
            BaserunningEvent::TookExtraBase { runner, to: Base::Third } if runner == "r1"
        )));

        let mut punchout = runner_on_first(None, None);
        punchout.calls.hit_and_run = true;
        punchout.rates = certain("k");
        let mut struck_out = false;
        for seed in 0..40 {
            let result = Sim::from_seed(seed).resolve(&punchout);
            if result.outcome == PlateOutcome::Strikeout {
                assert_eq!(result.call_note, Some(CallNote::HitAndRunFailed));
                struck_out = true;
            } else {
                assert_eq!(result.call_note, Some(CallNote::HitAndRun));
            }
        }
        assert!(struck_out, "a hit-and-run still strikes out sometimes");
    }

    #[test]
    fn a_hit_and_run_that_is_not_a_hit_or_a_strikeout_stays_the_call() {
        let mut input = runner_on_first(None, None);
        input.calls.hit_and_run = true;
        input.rates = certain("out");
        let result = Sim::from_seed(1).resolve(&input);
        assert!(!result.outcome.is_hit());
        assert_ne!(result.outcome, PlateOutcome::Strikeout);
        assert_eq!(result.call_note, Some(CallNote::HitAndRun));
    }

    #[test]
    fn a_hit_and_run_with_nobody_on_first_is_not_attempted() {
        let mut input = sample_input(false);
        input.calls.hit_and_run = true;
        let result = Sim::from_seed(1).resolve(&input);
        assert_eq!(result.call_note, Some(CallNote::HitAndRunNoRunner));
    }

    #[test]
    fn a_plain_plate_appearance_has_no_call_note() {
        let result = Sim::from_seed(1).resolve(&sample_input(false));
        assert_eq!(result.call_note, None);
    }

    fn league_line_hitter() -> HitterRates {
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

    fn assert_legal_count(result: &PaResult) {
        assert!(!result.pitches.is_empty());
        let last = result.pitches.last().unwrap();
        match result.outcome {
            PlateOutcome::Strikeout => {
                assert_eq!(last.kind, PitchKind::SwingingStrike);
                assert_eq!(last.strikes, 3);
                assert!(last.balls <= 3);
                assert!(result.pitches.len() >= 3);
            }
            PlateOutcome::Walk => {
                assert_eq!(last.kind, PitchKind::Ball);
                assert_eq!(last.balls, 4);
                assert!(last.strikes <= 2);
                assert!(result.pitches.len() >= 4);
            }
            PlateOutcome::IntentionalWalk => {
                assert_eq!(result.pitches.len(), 4);
                assert!(result
                    .pitches
                    .iter()
                    .all(|pitch| pitch.kind == PitchKind::Ball));
            }
            PlateOutcome::HitByPitch => {
                assert_eq!(last.kind, PitchKind::HitByPitch);
                assert!(last.balls <= 3 && last.strikes <= 2);
            }
            PlateOutcome::CaughtStealing | PlateOutcome::PickedOff => {
                assert_eq!(result.pitches.len(), 1);
            }
            PlateOutcome::HeldSteal => {
                assert!(result.pitches.is_empty());
            }
            _ => {
                assert_eq!(last.kind, PitchKind::InPlay);
                assert!(last.balls <= 3 && last.strikes <= 2);
            }
        }
        for pitch in &result.pitches {
            assert!(pitch.balls <= 4);
            assert!(pitch.strikes <= 3);
        }
    }

    fn sample_input(intentional_walk: bool) -> PaInput {
        PaInput {
            hitter_id: "batter".into(),
            hitter_name: "Batter".into(),
            rates: stub_300(),
            wrc_plus: 140.0,
            pitcher_id: "pitcher".into(),
            pitcher_name: "Pitcher".into(),
            pitcher: average_pitcher(),
            hitter_batted_balls: BattedBallRates::default(),
            pitcher_batted_balls: BattedBallRates::default(),
            defense: 0.0,
            fielders: Vec::new(),
            situation: Situation {
                inning: 1,
                half: Half::Top,
                outs: 0,
                bases: Bases::empty(),
                away_score: 0,
                home_score: 0,
                pitcher_fatigue: 10.0,
                pitcher_ceiling: 100.0,
                postseason: false,
            },
            park: average_park(),
            weather: Some("crosswind".into()),
            calls: PrePaCalls {
                intentional_walk,
                ..PrePaCalls::default()
            },
            running: Running::default(),
        }
    }

    fn fielder(id: &str, position: Position, rating: f64) -> Fielder {
        Fielder {
            id: id.into(),
            name: id.into(),
            position,
            rating,
        }
    }

    fn league_fielders() -> Vec<Fielder> {
        vec![
            fielder("p", Position::Pitcher, 0.0),
            fielder("c", Position::Catcher, 0.0),
            fielder("1b", Position::First, 0.0),
            fielder("2b", Position::Second, 0.0),
            fielder("3b", Position::Third, 0.0),
            fielder("ss", Position::Shortstop, 0.0),
            fielder("lf", Position::Left, 0.0),
            fielder("cf", Position::Center, 0.0),
            fielder("rf", Position::Right, 0.0),
        ]
    }

    #[test]
    fn a_reached_on_error_forces_runners_and_is_not_a_hit() {
        let bases = Bases {
            first: Some("r1".into()),
            second: Some("r2".into()),
            third: Some("r3".into()),
        };
        let adv = advance(
            &bases,
            "batter",
            PlateOutcome::ReachedOnError,
            0,
            AdvanceOptions {
                take_extra_base: false,
            },
        );
        assert_eq!(adv.outs_added, 0);
        assert_eq!(adv.runs_scored, 1);
        assert_eq!(adv.bases.first.as_deref(), Some("batter"));
        assert_eq!(adv.bases.second.as_deref(), Some("r1"));
        assert_eq!(adv.bases.third.as_deref(), Some("r2"));
        assert!(PlateOutcome::ReachedOnError.is_at_bat());
        assert!(!PlateOutcome::ReachedOnError.is_hit());
    }

    #[test]
    fn league_average_defense_reaches_on_error_about_seven_times_in_a_thousand() {
        let mut input = sample_input(false);
        input.rates = HitterRates {
            k: LEAGUE_K,
            bb: LEAGUE_BB,
            hbp: LEAGUE_HBP,
            single: LEAGUE_H * 0.75,
            double: LEAGUE_H * 0.22,
            triple: LEAGUE_H * 0.03,
            hr: LEAGUE_HR,
            bip_out: 1.0 - (LEAGUE_K + LEAGUE_BB + LEAGUE_HBP + LEAGUE_H + LEAGUE_HR),
        };
        input.pitcher = average_pitcher();
        input.fielders = league_fielders();
        let sample = 40_000;
        let mut sim = Sim::from_seed(20_261_113);
        let mut errors = 0;
        for _ in 0..sample {
            let result = sim.resolve(&input);
            if result.outcome == PlateOutcome::ReachedOnError {
                errors += 1;
                assert!(result.fielding.error.is_some());
                assert_eq!(result.change.outs_added, 0);
                assert!(!result.outcome.is_hit());
            }
        }
        let rate = errors as f64 / sample as f64;
        assert!(
            (rate - LEAGUE_ERROR_RATE).abs() < 0.002,
            "reached on error {rate} over {sample} plate appearances"
        );
    }

    #[test]
    fn a_poor_defense_is_charged_with_more_errors_than_a_good_one() {
        let mut input = sample_input(false);
        input.rates = HitterRates {
            k: LEAGUE_K,
            bb: LEAGUE_BB,
            hbp: LEAGUE_HBP,
            single: LEAGUE_H * 0.75,
            double: LEAGUE_H * 0.22,
            triple: LEAGUE_H * 0.03,
            hr: LEAGUE_HR,
            bip_out: 1.0 - (LEAGUE_K + LEAGUE_BB + LEAGUE_HBP + LEAGUE_H + LEAGUE_HR),
        };
        input.pitcher = average_pitcher();
        input.fielders = league_fielders();
        let sample = 30_000;
        let mut poor_input = input.clone();
        poor_input.defense = -10.0;
        let mut good_input = input;
        good_input.defense = 10.0;
        let mut poor_sim = Sim::from_seed(20_261_114);
        let mut good_sim = Sim::from_seed(20_261_114);
        let poor = (0..sample)
            .filter(|_| poor_sim.resolve(&poor_input).outcome == PlateOutcome::ReachedOnError)
            .count();
        let good = (0..sample)
            .filter(|_| good_sim.resolve(&good_input).outcome == PlateOutcome::ReachedOnError)
            .count();
        assert!(
            poor > good,
            "poor defense {poor} errors, good defense {good} errors"
        );
    }

    #[test]
    fn a_ground_ball_error_is_usually_an_infielder_and_a_fly_ball_an_outfielder() {
        let fielders = league_fielders();
        let mut sim = Sim::from_seed(20_261_115);
        let mut ground_infield = 0;
        let mut fly_outfield = 0;
        let sample = 400;
        for _ in 0..sample {
            let ground = charge_error(&mut sim.rng, &fielders, PlateOutcome::GroundOut).unwrap();
            if !matches!(
                ground.position,
                Position::Left | Position::Center | Position::Right
            ) {
                ground_infield += 1;
            }
            let fly = charge_error(&mut sim.rng, &fielders, PlateOutcome::FlyOut).unwrap();
            if matches!(
                fly.position,
                Position::Left | Position::Center | Position::Right
            ) {
                fly_outfield += 1;
            }
        }
        assert!(
            ground_infield * 4 > sample * 3,
            "{ground_infield} of {sample} ground-ball errors were infielders"
        );
        assert!(
            fly_outfield * 10 > sample * 7,
            "{fly_outfield} of {sample} fly-ball errors were outfielders"
        );
    }

    #[test]
    fn a_poor_glove_is_charged_more_often_than_a_good_one() {
        let poor = vec![
            fielder("ss", Position::Shortstop, -2.0),
            fielder("2b", Position::Second, 0.0),
        ];
        let good = vec![
            fielder("ss", Position::Shortstop, 2.0),
            fielder("2b", Position::Second, 0.0),
        ];
        let mut sim = Sim::from_seed(20_261_116);
        let sample = 2_000;
        let poor_ss = (0..sample)
            .filter(|_| {
                charge_error(&mut sim.rng, &poor, PlateOutcome::GroundOut)
                    .unwrap()
                    .fielder_id
                    == "ss"
            })
            .count();
        let good_ss = (0..sample)
            .filter(|_| {
                charge_error(&mut sim.rng, &good, PlateOutcome::GroundOut)
                    .unwrap()
                    .fielder_id
                    == "ss"
            })
            .count();
        assert!(
            poor_ss > good_ss + sample / 5,
            "poor {poor_ss}, good {good_ss}"
        );
    }

    #[test]
    fn dice_report_the_roll_that_drew_the_outcome() {
        let mut input = sample_input(false);
        input.park = Park {
            hr_factor: Some(1.3),
            ..run_park(1.1)
        };
        let mut sim = Sim::from_seed(4_040);
        for _ in 0..2_000 {
            let result = sim.resolve(&input);
            let dice = result.dice.expect("a swing reads the table");
            assert!((0.0..1.0).contains(&dice.roll));
            assert_eq!(dice.park, input.park);
            let read = read_outcome(&dice.probabilities, dice.roll);
            if read == PlateOutcome::BipOut {
                assert!(!result.outcome.is_hit() || result.outcome == PlateOutcome::Single);
            } else {
                assert_eq!(read, result.outcome);
            }
            assert!(
                dice.neutral_park.hr < dice.probabilities.hr,
                "the park lifts home runs"
            );
        }
    }

    #[test]
    fn dice_are_absent_when_no_table_is_read() {
        let mut sim = Sim::from_seed(9);
        assert!(sim.resolve(&sample_input(true)).dice.is_none());
        let mut bunt = sample_input(false);
        bunt.calls.bunt = true;
        assert!(sim.resolve(&bunt).dice.is_none());
    }

    #[test]
    fn neutral_park_table_matches_the_table_in_a_neutral_park() {
        let input = sample_input(false);
        let mut sim = Sim::from_seed(11);
        let dice = sim.resolve(&input).dice.unwrap();
        assert_eq!(dice.neutral_park, dice.probabilities);
    }

    #[test]
    fn hold_is_the_default_and_leaves_the_running_game_where_it_was() {
        assert_eq!(Running::default().hold_runner, HoldRunner::Hold);
        let parsed: Running = serde_json::from_str("{}").unwrap();
        assert_eq!(parsed.hold_runner, HoldRunner::Hold);
        let tight: Running = serde_json::from_str(r#"{"hold_runner": "tight"}"#).unwrap();
        assert_eq!(tight.hold_runner, HoldRunner::Tight);
        let behind: Running = serde_json::from_str(r#"{"hold_runner": "behind"}"#).unwrap();
        assert_eq!(behind.hold_runner, HoldRunner::Behind);

        assert_eq!(held_steal_success(0.79, HoldRunner::Hold), 0.79);
        assert_eq!(pickoff_on_steal(HoldRunner::Hold), PICKOFF_ON_STEAL);
        let rates = average_pitcher();
        assert_eq!(held_pitcher_rates(&rates, HoldRunner::Hold), rates);
    }

    #[test]
    fn holding_tight_throws_out_more_runners_and_playing_behind_fewer() {
        let tight = held_steal_success(0.79, HoldRunner::Tight);
        let behind = held_steal_success(0.79, HoldRunner::Behind);
        assert!((tight - 0.736).abs() < 0.005, "tight {tight}");
        assert!((behind - 0.843).abs() < 0.005, "behind {behind}");
        assert_eq!(held_steal_success(1.0, HoldRunner::Tight), 1.0);
        assert_eq!(held_steal_success(0.0, HoldRunner::Behind), 0.0);
        assert!(pickoff_on_steal(HoldRunner::Tight) > PICKOFF_ON_STEAL);
        assert!(pickoff_on_steal(HoldRunner::Behind) < PICKOFF_ON_STEAL);
    }

    #[test]
    fn the_hold_is_on_only_with_a_runner_on_first_and_second_open() {
        let mut bases = Bases::empty();
        assert!(!holding_first(&bases));
        bases.first = Some("r1".into());
        assert!(holding_first(&bases));
        bases.third = Some("r3".into());
        assert!(holding_first(&bases));
        bases.second = Some("r2".into());
        assert!(!holding_first(&bases));
    }

    #[test]
    fn holding_tight_costs_the_pitcher_and_playing_behind_takes_hits_away() {
        let rates = average_pitcher();
        let tight = held_pitcher_rates(&rates, HoldRunner::Tight);
        assert!(tight.bb > rates.bb && tight.h > rates.h && tight.hr > rates.hr);
        assert!(tight.k < rates.k);
        assert_eq!(tight.hbp, rates.hbp);
        let behind = held_pitcher_rates(&rates, HoldRunner::Behind);
        assert!(behind.h < rates.h);
        assert_eq!(
            (behind.k, behind.bb, behind.hbp, behind.hr),
            (rates.k, rates.bb, rates.hbp, rates.hr)
        );
    }

    #[test]
    fn a_tight_hold_throws_out_more_runners_who_go() {
        let mut hold = runner_on_first(Some(rated("r1", Some(0.79), None)), None);
        hold.running.steal_attempt_rate = Some(SELECTIVE_STEAL_ATTEMPT_RATE);
        let mut tight = hold.clone();
        tight.running.hold_runner = HoldRunner::Tight;
        let mut behind = hold.clone();
        behind.running.hold_runner = HoldRunner::Behind;
        let hold_share = steal_share(&hold, 46);
        let tight_share = steal_share(&tight, 46);
        let behind_share = steal_share(&behind, 46);
        assert!((hold_share - 0.79).abs() < 0.03, "hold {hold_share}");
        assert!((tight_share - 0.736).abs() < 0.03, "tight {tight_share}");
        assert!((behind_share - 0.843).abs() < 0.03, "behind {behind_share}");
        let tight_pickoffs = pickoff_share(&tight, 47);
        assert!(
            (tight_pickoffs - pickoff_on_steal(HoldRunner::Tight)).abs() < 0.02,
            "tight pickoffs {tight_pickoffs}"
        );
    }

    #[test]
    fn a_checked_steal_of_second_feels_the_hold() {
        let mut hold = runner_on_first(Some(rated("r1", Some(0.79), None)), None);
        hold.calls.steal = true;
        hold.running.steal_targets = vec![StealTarget::Second];
        let mut tight = hold.clone();
        tight.running.hold_runner = HoldRunner::Tight;
        let safe = |input: &PaInput| {
            let mut sim = Sim::from_seed(48);
            (0..4_000)
                .filter(|_| {
                    sim.resolve(input)
                        .baserunning
                        .iter()
                        .any(|event| matches!(event, BaserunningEvent::StolenBase { .. }))
                })
                .count()
        };
        assert!(
            safe(&tight) + 120 < safe(&hold),
            "tight {} hold {}",
            safe(&tight),
            safe(&hold)
        );
    }

    #[test]
    fn the_batter_feels_the_hold_only_while_it_is_on() {
        let mut hold = runner_on_first(None, None);
        hold.calls.steal = false;
        let mut tight = hold.clone();
        tight.running.hold_runner = HoldRunner::Tight;
        let mut behind = hold.clone();
        behind.running.hold_runner = HoldRunner::Behind;
        let hits = |input: &PaInput| {
            let mut sim = Sim::from_seed(49);
            (0..20_000)
                .filter(|_| sim.resolve(input).outcome.is_hit())
                .count()
        };
        let (held, tightened, behind_hits) = (hits(&hold), hits(&tight), hits(&behind));
        assert!(tightened > held, "tight {tightened} hold {held}");
        assert!(behind_hits < held, "behind {behind_hits} hold {held}");

        // With second taken the first baseman is not holding, so every setting plays the same.
        for input in [&mut hold, &mut tight, &mut behind] {
            input.situation.bases.second = Some("r2".into());
        }
        for seed in 0..50 {
            let plain = Sim::from_seed(seed).resolve(&hold);
            assert_eq!(Sim::from_seed(seed).resolve(&tight), plain);
            assert_eq!(Sim::from_seed(seed).resolve(&behind), plain);
        }
    }
}
