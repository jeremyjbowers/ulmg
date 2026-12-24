//! Finished ratings, plate-appearance contracts, and the game objects they share.
//!
//! The sim reads the ratings it is given. It does not compute them.

use serde::{Deserialize, Serialize};

pub type PlayerId = String;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Position {
    #[serde(rename = "P")]
    Pitcher,
    #[serde(rename = "C")]
    Catcher,
    #[serde(rename = "1B")]
    First,
    #[serde(rename = "2B")]
    Second,
    #[serde(rename = "3B")]
    Third,
    #[serde(rename = "SS")]
    Shortstop,
    #[serde(rename = "LF")]
    Left,
    #[serde(rename = "CF")]
    Center,
    #[serde(rename = "RF")]
    Right,
    #[serde(rename = "DH")]
    Dh,
}

impl Position {
    pub fn label(self) -> &'static str {
        match self {
            Self::Pitcher => "P",
            Self::Catcher => "C",
            Self::First => "1B",
            Self::Second => "2B",
            Self::Third => "3B",
            Self::Shortstop => "SS",
            Self::Left => "LF",
            Self::Center => "CF",
            Self::Right => "RF",
            Self::Dh => "DH",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PitcherRole {
    Starter,
    Reliever,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Side {
    Away,
    Home,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Half {
    Top,
    Bottom,
}

impl Half {
    pub fn name(self) -> &'static str {
        match self {
            Self::Top => "Top",
            Self::Bottom => "Bottom",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    InProgress,
    Final,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Base {
    First,
    Second,
    Third,
    /// The plate. A stolen base here scores the runner.
    Home,
}

/// A base a checked steal sends a runner toward. The wire names are second, third, and home.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StealTarget {
    Second,
    Third,
    Home,
}

/// How the fielding club plays the runner on first while second is open. The wire names are
/// hold, tight, and behind. Hold is the major-league norm the steal ratings were measured under.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum HoldRunner {
    /// The first baseman on the bag. Steals and batters play at their card rates.
    #[default]
    Hold,
    /// Slide step and throws over. Fewer steals succeed, more runners who go are picked off,
    /// and the pitcher is a little easier to hit.
    Tight,
    /// The first baseman plays behind the runner. More steals succeed, fewer pickoffs,
    /// and fewer ground balls get through for hits.
    Behind,
}

/// A non-empty set is the bases the manager checked. Empty is not a checked steal.
/// A runner can take an occupied base only when the runner on that base is also going.
pub fn validate_steal_targets(targets: &[StealTarget], bases: &Bases) -> Result<(), String> {
    if targets.is_empty() {
        return Ok(());
    }
    let mut seen = [false; 3];
    for target in targets {
        let index = match target {
            StealTarget::Second => 0,
            StealTarget::Third => 1,
            StealTarget::Home => 2,
        };
        if seen[index] {
            return Err(format!("{:?} is listed twice", target));
        }
        seen[index] = true;
    }
    let going = |target: StealTarget| targets.contains(&target);
    if going(StealTarget::Home) && bases.third.is_none() {
        return Err("a steal of home needs a runner on third".to_string());
    }
    if going(StealTarget::Third) {
        if bases.second.is_none() {
            return Err("a steal of third needs a runner on second".to_string());
        }
        if bases.third.is_some() && !going(StealTarget::Home) {
            return Err("third is occupied, and the runner there is not going".to_string());
        }
    }
    if going(StealTarget::Second) {
        if bases.first.is_none() {
            return Err("a steal of second needs a runner on first".to_string());
        }
        if bases.second.is_some() && !going(StealTarget::Third) {
            return Err("second is occupied, and the runner there is not going".to_string());
        }
    }
    Ok(())
}

/// Hitter outcomes per plate appearance. The eight rates sum to 1.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct HitterRates {
    pub k: f64,
    pub bb: f64,
    pub hbp: f64,
    pub single: f64,
    pub double: f64,
    pub triple: f64,
    pub hr: f64,
    pub bip_out: f64,
}

impl HitterRates {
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

    /// Hits that are not home runs. The matchup splits this rate.
    pub fn non_hr_hits(&self) -> f64 {
        self.single + self.double + self.triple
    }

    pub fn hits(&self) -> f64 {
        self.non_hr_hits() + self.hr
    }
}

/// Pitcher outcomes per batter faced. `h` is hits that are not home runs.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct PitcherRates {
    pub k: f64,
    pub bb: f64,
    pub hbp: f64,
    pub hr: f64,
    pub h: f64,
}

/// Shares of batted balls hit on the ground, in the air, and on a line. The three sum to 1.
/// A card that leaves them out is league average.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct BattedBallRates {
    pub gb: f64,
    pub fb: f64,
    pub ld: f64,
}

impl Default for BattedBallRates {
    fn default() -> Self {
        Self {
            gb: crate::sim::LEAGUE_GB,
            fb: crate::sim::LEAGUE_FB,
            ld: crate::sim::LEAGUE_LD,
        }
    }
}

impl BattedBallRates {
    pub fn sum(&self) -> f64 {
        self.gb + self.fb + self.ld
    }
}

/// One higher-is-better number, and the position it was measured at.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct DefenseRating {
    pub rating: f64,
    pub measured_at: Position,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct Park {
    pub id: String,
    /// Fallback multiplier for an event with no score of its own. 1.0 is average.
    pub run_factor: f64,
    /// Singles, doubles, triples and home runs. 1.0 is average. Absent uses `run_factor`.
    #[serde(default)]
    pub single_factor: Option<f64>,
    #[serde(default)]
    pub double_factor: Option<f64>,
    #[serde(default)]
    pub triple_factor: Option<f64>,
    #[serde(default)]
    pub hr_factor: Option<f64>,
}

impl Default for Park {
    fn default() -> Self {
        Self {
            id: "neutral".into(),
            run_factor: 1.0,
            single_factor: None,
            double_factor: None,
            triple_factor: None,
            hr_factor: None,
        }
    }
}

impl Park {
    /// The multiplier for one event. A missing score uses the park's run factor.
    pub fn event_factor(&self, factor: Option<f64>) -> f64 {
        factor.unwrap_or(self.run_factor)
    }
}

/// Sample the fatigue line is drawn from. Not an outcome rating.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct FatigueProfile {
    /// Shown on the card. The line follows how he enters the game: the starter takes his start line, anyone else his relief line.
    pub role: PitcherRole,
    pub age: u8,
    /// Batters faced per start, already regressed toward the league for a thin sample.
    /// A profile without one reads as 0 and draws the league's line (`fatigue::base_ceiling`).
    #[serde(default)]
    pub start_batters: f64,
    /// Batters faced per relief appearance, already regressed toward the league for a thin sample.
    #[serde(default)]
    pub relief_batters: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct BatterCard {
    pub id: PlayerId,
    pub name: String,
    pub position: Position,
    pub defense: DefenseRating,
    pub wrc_plus: f64,
    pub rates: HitterRates,
    #[serde(default)]
    pub batted_balls: BattedBallRates,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct PitcherCard {
    pub id: PlayerId,
    pub name: String,
    pub defense: DefenseRating,
    pub rates: PitcherRates,
    pub fatigue: FatigueProfile,
    #[serde(default)]
    pub batted_balls: BattedBallRates,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TeamFixture {
    pub id: String,
    pub name: String,
    pub home_park_id: String,
    pub lineup: Vec<BatterCard>,
    pub pitchers: Vec<PitcherCard>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct GameFixture {
    pub postseason: bool,
    pub parks: Vec<Park>,
    /// Accepted and ignored. Weather has no effect until a weather file exists.
    pub weather: Option<String>,
    pub away: TeamFixture,
    pub home: TeamFixture,
}

/// The stub used by the distribution check. One hitter, one pitcher, one defense, one park.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct DistributionFixture {
    pub id: PlayerId,
    pub wrc_plus: f64,
    pub rates: HitterRates,
    pub pitcher: PitcherRates,
    pub defense: DefenseRating,
    pub park: Park,
    pub weather: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct PrePaCalls {
    pub steal: bool,
    pub hit_and_run: bool,
    pub bunt: bool,
    pub intentional_walk: bool,
    /// Honored only with a runner on third and fewer than two outs.
    #[serde(default)]
    pub infield_in: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct Bases {
    pub first: Option<PlayerId>,
    pub second: Option<PlayerId>,
    pub third: Option<PlayerId>,
}

impl Bases {
    pub fn empty() -> Self {
        Self::default()
    }

    pub fn count(&self) -> u8 {
        u8::from(self.first.is_some())
            + u8::from(self.second.is_some())
            + u8::from(self.third.is_some())
    }

    pub fn any(&self) -> bool {
        self.count() > 0
    }
}

/// One runner's ratings from his card season. A missing number falls back to the league constant.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RunnerRating {
    pub id: PlayerId,
    /// Chance a steal succeeds, 0 to 1.
    #[serde(default)]
    pub steal_success: Option<f64>,
    /// FanGraphs Spd.
    #[serde(default)]
    pub spd: Option<f64>,
}

/// The ratings of the runners on base, carried beside `Bases`, which stores ids only.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct BaseRunners {
    #[serde(default)]
    pub first: Option<RunnerRating>,
    #[serde(default)]
    pub second: Option<RunnerRating>,
    #[serde(default)]
    pub third: Option<RunnerRating>,
}

impl BaseRunners {
    /// The rating carried for this runner, wherever it was given.
    pub fn for_runner(&self, id: &str) -> Option<&RunnerRating> {
        [&self.first, &self.second, &self.third]
            .into_iter()
            .flatten()
            .find(|rating| rating.id == id)
    }
}

/// Baserunning ratings for one plate appearance. Empty means every runner runs at the league constants.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct Running {
    #[serde(default)]
    pub runners: BaseRunners,
    /// Plate-appearance-weighted league Spd for the card season.
    #[serde(default)]
    pub league_spd: Option<f64>,
    /// Shrunk caught-stealing rate of the catcher. None is the league rate, which leaves the card rate.
    #[serde(default)]
    pub catcher_cs: Option<f64>,
    /// Season steal attempts per time reaching first. None leaves the card rate.
    /// Above the selective rate, the draw lowers success.
    #[serde(default)]
    pub steal_attempt_rate: Option<f64>,
    /// The batting club's own tries at second per time reaching first this season. When set, a
    /// steal of second is measured against MLB's rate at second instead of `steal_attempt_rate`.
    #[serde(default)]
    pub second_steal_attempt_rate: Option<f64>,
    /// The batting club's own tries at third per time reaching first this season. When set, a
    /// steal of third is measured against MLB's rate at third instead of `steal_attempt_rate`.
    #[serde(default)]
    pub third_steal_attempt_rate: Option<f64>,
    /// A successful steal of second, with third open, stops before the batter.
    /// A checked set ignores this and does not offer third.
    #[serde(default)]
    pub hold_second_steal: bool,
    /// Destinations the manager checked. Empty keeps the single open-base steal.
    #[serde(default)]
    pub steal_targets: Vec<StealTarget>,
    /// How the fielding club plays the runner on first. Read only with a runner on first and second open.
    #[serde(default)]
    pub hold_runner: HoldRunner,
}

impl Running {
    /// Each rating must name the runner on its base and hold usable numbers.
    pub fn check(&self, bases: &Bases) -> Result<(), String> {
        let pairs = [
            ("first", &self.runners.first, &bases.first),
            ("second", &self.runners.second, &bases.second),
            ("third", &self.runners.third, &bases.third),
        ];
        for (base, rating, runner) in pairs {
            let Some(rating) = rating else { continue };
            if runner.as_deref() != Some(rating.id.as_str()) {
                return Err(format!(
                    "the rating on {base} is for {}, but {} is on {base}",
                    rating.id,
                    runner.as_deref().unwrap_or("nobody")
                ));
            }
            if let Some(rate) = rating.steal_success {
                if !(0.0..=1.0).contains(&rate) {
                    return Err(format!("steal_success for {} must be 0 to 1", rating.id));
                }
            }
            if let Some(spd) = rating.spd {
                if !spd.is_finite() || spd < 0.0 {
                    return Err(format!(
                        "spd for {} must be a number of at least 0",
                        rating.id
                    ));
                }
            }
        }
        if let Some(league) = self.league_spd {
            if !league.is_finite() || league <= 0.0 {
                return Err("league_spd must be a number above 0".to_string());
            }
        }
        if let Some(cs) = self.catcher_cs {
            if !(0.0..=1.0).contains(&cs) {
                return Err("catcher_cs must be 0 to 1".to_string());
            }
        }
        for (name, rate) in [
            ("steal_attempt_rate", self.steal_attempt_rate),
            ("second_steal_attempt_rate", self.second_steal_attempt_rate),
            ("third_steal_attempt_rate", self.third_steal_attempt_rate),
        ] {
            if let Some(rate) = rate {
                if !rate.is_finite() || rate < 0.0 {
                    return Err(format!("{name} must be a number of at least 0"));
                }
            }
        }
        validate_steal_targets(&self.steal_targets, bases)
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Situation {
    pub inning: u8,
    pub half: Half,
    pub outs: u8,
    pub bases: Bases,
    pub away_score: u32,
    pub home_score: u32,
    /// Effort already spent by the pitcher on the mound. The sim receives it and does not spend it.
    pub pitcher_fatigue: f64,
    pub pitcher_ceiling: f64,
    pub postseason: bool,
}

/// What the state machine hands the sim. The sim stores none of it.
#[derive(Debug, Clone, PartialEq)]
pub struct PaInput {
    pub hitter_id: PlayerId,
    pub hitter_name: String,
    pub rates: HitterRates,
    /// On the input because the state machine already knows it. The sim does not draw with it.
    pub wrc_plus: f64,
    pub pitcher_id: PlayerId,
    pub pitcher_name: String,
    pub pitcher: PitcherRates,
    pub hitter_batted_balls: BattedBallRates,
    pub pitcher_batted_balls: BattedBallRates,
    /// One higher-is-better number for the defense on the field.
    pub defense: f64,
    /// The fielders who can be charged when a ball in play is an error.
    pub fielders: Vec<Fielder>,
    pub situation: Situation,
    pub park: Park,
    pub weather: Option<String>,
    pub calls: PrePaCalls,
    /// Ratings of the runners in `situation.bases`, and the league speed they are measured against.
    pub running: Running,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PitchKind {
    Ball,
    CalledStrike,
    SwingingStrike,
    Foul,
    InPlay,
    HitByPitch,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct Pitch {
    pub kind: PitchKind,
    /// Count after this pitch. Contact and hit-by-pitch do not add a ball or a strike.
    pub balls: u8,
    pub strikes: u8,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct Count {
    pub balls: u8,
    pub strikes: u8,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PlateOutcome {
    Strikeout,
    Walk,
    HitByPitch,
    IntentionalWalk,
    Single,
    Double,
    Triple,
    HomeRun,
    /// A ball-in-play out that holds every runner. The sim draws the three kinds below instead.
    BipOut,
    GroundOut,
    FlyOut,
    LineOut,
    GroundedIntoDoublePlay,
    SacrificeFly,
    BuntSacrifice,
    BuntSingle,
    BuntOut,
    CaughtStealing,
    /// A runner going on a steal was picked off. An out, like a caught stealing.
    PickedOff,
    /// The steal of second succeeded and third is open. The batter has not hit yet.
    HeldSteal,
    /// The batter reaches and a fielder is charged. An at-bat, and not a hit.
    ReachedOnError,
}

impl PlateOutcome {
    pub fn name(self) -> &'static str {
        match self {
            Self::Strikeout => "struck out",
            Self::Walk => "walked",
            Self::HitByPitch => "was hit by a pitch",
            Self::IntentionalWalk => "was intentionally walked",
            Self::Single => "singled",
            Self::Double => "doubled",
            Self::Triple => "tripled",
            Self::HomeRun => "homered",
            Self::BipOut => "was out on a ball in play",
            Self::GroundOut => "grounded out",
            Self::FlyOut => "flied out",
            Self::LineOut => "lined out",
            Self::GroundedIntoDoublePlay => "grounded into a double play",
            Self::SacrificeFly => "hit a sacrifice fly",
            Self::BuntSacrifice => "sacrificed",
            Self::BuntSingle => "bunted for a hit",
            Self::BuntOut => "bunted into an out",
            Self::CaughtStealing => "was caught stealing",
            Self::PickedOff => "was picked off",
            Self::HeldSteal => "stole",
            Self::ReachedOnError => "reached on an error",
        }
    }

    pub fn is_hit(self) -> bool {
        matches!(
            self,
            Self::Single | Self::Double | Self::Triple | Self::HomeRun | Self::BuntSingle
        )
    }

    pub fn is_at_bat(self) -> bool {
        !matches!(
            self,
            Self::Walk
                | Self::HitByPitch
                | Self::IntentionalWalk
                | Self::BuntSacrifice
                | Self::SacrificeFly
                | Self::HeldSteal
        )
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BaseOutRunChange {
    pub outs_added: u8,
    pub runs_scored: u8,
    pub bases: Bases,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum BaserunningEvent {
    Scored { runner: PlayerId },
    TookExtraBase { runner: PlayerId, to: Base },
    StolenBase { runner: PlayerId, to: Base },
    CaughtStealing { runner: PlayerId, at: Base },
    PickedOff { runner: PlayerId, at: Base },
}

/// A fielder charged with a reached-on-error.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ChargedError {
    pub fielder_id: PlayerId,
    pub fielder_name: String,
    pub position: Position,
}

/// One defender the sim can charge with an error.
#[derive(Debug, Clone, PartialEq)]
pub struct Fielder {
    pub id: PlayerId,
    pub name: String,
    pub position: Position,
    pub rating: f64,
}

/// What a called steal or hit-and-run did, when the baserunning events do not already say.
/// A steal that was tried is a `StolenBase`, a `CaughtStealing`, or a `PickedOff`. The log names that event.
/// One of these is set when the steal was not tried, or when a hit-and-run was called.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CallNote {
    /// Steal was called and no runner had the next base open.
    StealHeld,
    /// Hit-and-run was called with nobody on first.
    HitAndRunNoRunner,
    /// Hit-and-run was on and the batter got a hit.
    HitAndRunSucceeded,
    /// Hit-and-run was on and the batter struck out.
    HitAndRunFailed,
    /// Hit-and-run was on. The at-bat was neither a hit nor a strikeout.
    HitAndRun,
}

/// Fielding resolved inside the plate appearance. Not a separate catch and throw.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Fielding {
    pub rating: f64,
    pub in_play: bool,
    /// Set when the batter reached on an error.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<ChargedError>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PaResult {
    pub batter_id: PlayerId,
    pub pitcher_id: PlayerId,
    pub outcome: PlateOutcome,
    /// False when a baserunning out ended the plate appearance before the batter finished.
    pub batter_completed: bool,
    pub change: BaseOutRunChange,
    pub pitches: Vec<Pitch>,
    pub count: Count,
    pub baserunning: Vec<BaserunningEvent>,
    pub fielding: Fielding,
    /// Set when a steal was called and not tried, or when a hit-and-run was called.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub call_note: Option<CallNote>,
    /// The roll that drew the outcome and the table it was read against. Absent when no table was read.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub dice: Option<Dice>,
    /// The steal of second is in, third is open, and the batter has not been resolved.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub held_for_second_steal: bool,
    /// A steal, caught stealing, or pickoff finished. The batter has not been faced.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub baserunning_only: bool,
}

/// One read of the outcome table, reported for display. The draw is the same with or without it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Dice {
    /// The uniform roll in [0, 1), read against the table in the order strikeout, walk,
    /// hit by pitch, single, double, triple, home run, ball-in-play out.
    pub roll: f64,
    /// The table the roll was read against: matchup, park, defense and any hit-and-run.
    pub probabilities: crate::sim::OutcomeProbs,
    /// The same table in a neutral park, so the page can show what the park moved.
    pub neutral_park: crate::sim::OutcomeProbs,
    /// The park whose factors made the difference.
    pub park: Park,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LogEntry {
    pub inning: u8,
    pub half: Half,
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct LineScore {
    pub away: Vec<u32>,
    pub home: Vec<u32>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct Score {
    pub away: u32,
    pub home: u32,
}

/// Effort spent against the drawn ceiling. A batter of ordinary effort costs 1, so the ceiling is in batters.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FatigueState {
    pub effort: f64,
    pub ceiling: f64,
    pub pitches: u32,
    /// Batters faced this outing.
    #[serde(default)]
    pub batters: u32,
    pub outs_recorded: u32,
    pub runs_allowed: u32,
    /// Plate appearances already started after effort reached the ceiling.
    /// Each one past the line makes him easier to hit, until he leaves (`fatigue::tired_odds_factor`).
    #[serde(default)]
    pub batters_past_warning: u32,
}

pub fn load_json<T: for<'de> Deserialize<'de>>(path: &str) -> Result<T, String> {
    let raw = std::fs::read_to_string(path).map_err(|err| format!("read {path}: {err}"))?;
    serde_json::from_str(&raw).map_err(|err| format!("parse {path}: {err}"))
}
