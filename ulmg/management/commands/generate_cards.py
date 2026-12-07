# ABOUTME: Generates park-neutral engine cards, platoon splits included, for every player with a 1-mlb PlayerStatSeason in the card season.
# ABOUTME: Regenerating replaces the player's card and the season's league platoon line; --dry-run computes without saving.
from django.core.management.base import BaseCommand

from ulmg import cards, league, models, park


class Command(BaseCommand):
    help = (
        "Generate engine cards from a season of MLB stats (default: the year before the league season). "
        "Optional arguments, in order: --season, --dry-run, --only-without-platoon-line."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--season',
            type=int,
            default=None,
            help="Card season (defaults to the year before the league season)",
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Compute cards without saving them',
        )
        parser.add_argument(
            '--only-without-platoon-line',
            action='store_true',
            help="Do nothing when the card season already has a league platoon line (safe to run on every deploy)",
        )

    def card_fields(self, pss, career_pitch_stats, platoon=None, factors=None):
        # factors (park.neutral_factors) take his real home park out of the counts the rates read.
        fields = {
            "plate_appearances": None,
            "wrc_plus": None,
            "hitter_rates": cards.true_talent_hitter_rates(cards.park_neutral_hit_stats(pss.hit_stats, factors)),
            "hitter_batted_balls": None,
            "primary_position": None,
            "defense": None,
            "steal_success": None,
            "steal_attempt_rate": None,
            "spd": None,
            "batters_faced": None,
            "pitcher_rates": cards.true_talent_pitcher_rates(cards.park_neutral_pitch_stats(pss.pitch_stats, factors)),
            "pitcher_batted_balls": None,
            "fatigue": None,
        }
        splits = pss.split_stats or {}
        for hand in ("lhp", "rhp"):
            split = splits.get(f"bat_vs_{hand}")
            pitcher_hand = hand[0].upper()
            cell = cards.platoon_cell(cards.batting_side(pss.player.bats, pitcher_hand), pitcher_hand)
            prior = self.split_prior(fields["hitter_rates"], platoon, cell)
            fields[f"hitter_rates_vs_{hand}"] = cards.hitter_split_rates(cards.park_neutral_hit_stats(split, factors), prior)
            fields[f"plate_appearances_vs_{hand}"] = cards.split_count(split, "pa") if fields["hitter_rates"] else None
        for side in ("lhh", "rhh"):
            split = splits.get(f"pit_vs_{side}")
            cell = cards.platoon_cell(side[0].upper(), pss.player.throws)
            prior = self.split_prior(fields["pitcher_rates"], platoon, cell)
            fields[f"pitcher_rates_vs_{side}"] = cards.pitcher_split_rates(cards.park_neutral_pitch_stats(split, factors), prior)
            fields[f"batters_faced_vs_{side}"] = cards.split_count(split, "tbf") if fields["pitcher_rates"] else None

        if fields["hitter_rates"]:
            fielding = cards.fielding_from_stats(pss.fielding_stats)
            fields["plate_appearances"] = int(pss.hit_stats.get("pa"))
            fields["wrc_plus"] = pss.hit_stats.get("wrc_plus")
            fields["hitter_batted_balls"] = cards.batted_ball_rates(pss.hit_stats)
            fields["primary_position"] = cards.primary_position(fielding) or "DH"
            fields["defense"] = cards.defense_ratings(fielding)
            fields["steal_success"] = cards.steal_success(pss.hit_stats)
            fields["steal_attempt_rate"] = cards.steal_attempt_rate(pss.hit_stats)
            fields["spd"] = cards.speed(pss.hit_stats)

        if fields["pitcher_rates"]:
            fields["batters_faced"] = int(pss.pitch_stats.get("tbf"))
            fields["pitcher_batted_balls"] = cards.batted_ball_rates(pss.pitch_stats)
            fields["fatigue"] = cards.fatigue_profile(pss.pitch_stats, career_pitch_stats)

        return fields

    def stat_line_club(self, pss):
        """The club on his FanGraphs season line ("- - -" for two clubs), or the row's club when the line has none."""
        for stats in (pss.hit_stats, pss.pitch_stats):
            if stats and stats.get("mlb_org"):
                return stats["mlb_org"]
        return pss.mlb_org

    def split_prior(self, overall_rates, platoon, cell):
        """What a split regresses toward: the overall card moved by the league edge in its cell, when both are known."""
        if overall_rates is None or platoon is None or cell is None:
            return overall_rates
        return cards.add_platoon_edge(overall_rates, platoon, cell)

    def handle(self, *args, **options):
        season = options.get('season') or league.current_season() - 1
        dry_run = options.get('dry_run', False)

        if options.get('only_without_platoon_line') and models.LeaguePlatoonLine.objects.filter(season=season).exists():
            self.stdout.write(f"{season} already has a league platoon line; cards left as they are")
            return

        if dry_run:
            self.stdout.write(self.style.WARNING("DRY RUN: no cards will be saved"))

        stat_seasons = list(
            models.PlayerStatSeason.objects.filter(
                season=season, classification="1-mlb", is_career=False, player__isnull=False
            ).select_related("player").order_by("player__name")
        )
        career_pitching = dict(
            models.PlayerStatSeason.objects.filter(
                classification="1-mlb", is_career=True, player__in=[pss.player for pss in stat_seasons]
            ).values_list("player_id", "pitch_stats")
        )

        cells = cards.league_platoon_cells((pss.player.bats, pss.split_stats) for pss in stat_seasons)
        if not dry_run:
            models.LeaguePlatoonLine.objects.update_or_create(season=season, defaults={"cells": cells})
        platoon = cards.platoon_baselines(cells)
        sizes = ", ".join(f"{cell} {cells[cell]['pa']}" for cell in cells) or "no splits"
        if platoon is None:
            self.stdout.write(f"League platoon line for {season} ({sizes}): too thin, splits regress toward the card")
        else:
            self.stdout.write(f"League platoon line for {season} ({sizes})")

        venues = park.mlb_org_venues()
        total = len(stat_seasons)
        generated = 0
        as_played = 0
        self.stdout.write(f"Generating {season} cards from {total} 1-mlb stat seasons...")
        for idx, pss in enumerate(stat_seasons, start=1):
            venue = park.venue_for_mlb_org(self.stat_line_club(pss), venues)
            factors = park.neutral_factors(venue)
            fields = self.card_fields(pss, career_pitching.get(pss.player_id), platoon, factors)
            if not fields["hitter_rates"] and not fields["pitcher_rates"]:
                self.stdout.write(f"[{idx}/{total}] {pss.player}: no PA or TBF, skipped")
                continue

            if not dry_run:
                models.Card.objects.update_or_create(player=pss.player, season=season, defaults=fields)
            generated += 1
            if factors is None:
                as_played += 1
                self.stdout.write(f"[{idx}/{total}] {pss.player}")
            else:
                self.stdout.write(f"[{idx}/{total}] {pss.player} (park-neutral: {venue.name})")

        verb = "Would generate" if dry_run else "Generated"
        self.stdout.write(self.style.SUCCESS(f"{verb} {generated} cards for {season}"))
        if as_played:
            self.stdout.write(f"{as_played} cards kept their counts as played (no single scored home park)")

        if not dry_run:
            league_spd = models.Card.league_spd(season)
            shown = "none (no card has Spd)" if league_spd is None else f"{league_spd:.2f}"
            self.stdout.write(f"League Spd for {season}: {shown}")
