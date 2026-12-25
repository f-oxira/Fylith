"""Source-level regression checks for the Supabase Edge config-view renderer.

The offline Python suite cannot execute Deno, so keep these assertions focused on
ensuring the renderer continues to reference configuration the bot can set.
"""
from pathlib import Path
import unittest


FUNCTION_SOURCE = Path("supabase/functions/fylith-receipts/index.ts").read_text(encoding="utf-8")
CONFIG_VIEW_SOURCE = FUNCTION_SOURCE.split("function configEmbed(", 1)[1].split(
    "async function discordApiJson(", 1
)[0]


class FylithConfigViewSourceTests(unittest.TestCase):
    def test_view_includes_configurable_ticket_giveaway_and_blacklist_settings(self):
        for key in (
            "auto_transcript", "auto_transcript_dm", "delete_on_close",
            "ping_staff_team", "ping_high_staff", "ping_manager_on_report",
            "panel_message_general", "panel_message_staff", "starting_role_id",
            "winner_notify", "entry_requirement", "reason_mandatory", "log_actions",
        ):
            with self.subTest(key=key):
                self.assertIn(key, CONFIG_VIEW_SOURCE)

    def test_view_includes_configurable_role_and_channel_destinations(self):
        for key in (
            "staff_report_access_role_ids", "reopen_ticket_category_id",
            "ticket_move_category_ids", "handover_category_ids",
            "suggestions_channel_id", "suggestions_review_channel_id",
        ):
            with self.subTest(key=key):
                self.assertIn(key, CONFIG_VIEW_SOURCE)

    def test_listed_mentions_are_bounded_and_report_omitted_entries(self):
        self.assertIn('ids.slice(0, 4).map((id) => `<@&${id}>`)', CONFIG_VIEW_SOURCE)
        self.assertIn('ids.slice(0, 4).map((id) => `<#${id}>`)', CONFIG_VIEW_SOURCE)
        self.assertIn("ids.length > 4 ? `, +${ids.length - 4} more`", CONFIG_VIEW_SOURCE)

    def test_permissions_subcommand_has_its_own_permission_matrix(self):
        self.assertIn("function configPermissionsEmbed(", FUNCTION_SOURCE)
        self.assertIn('subcommand === "permissions" ? configPermissionsEmbed(guildId, config)', FUNCTION_SOURCE)
        for detail in (
            "Higher roles alone do not inherit access",
            "no hierarchy is inferred",
            "configured bot operators",
        ):
            with self.subTest(detail=detail):
                self.assertIn(detail, FUNCTION_SOURCE)
