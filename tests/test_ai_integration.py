"""Regression checks for hosting the AI assistant inside the main Gateway bot."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_ai_extension_does_not_create_a_second_discord_client():
    source = (ROOT / "cogs" / "ai.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    calls = [
        node for node in ast.walk(module)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "Client"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "discord"
    ]
    assert not calls, "The AI integration must reuse the existing Fylith bot client."


def test_ai_extension_registers_cog_listeners_and_setup():
    source = (ROOT / "cogs" / "ai.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    names = {
        node.name for node in module.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    assert "setup" in names
    assert "FyLithAIService" in names
    assert "AICommands" in names
    assert "@commands.Cog.listener()" in source


def test_ai_storage_is_separate_from_core_database():
    source = (ROOT / "cogs" / "ai.py").read_text(encoding="utf-8")
    assert ' / "ai.sqlite3"' in source
    assert ' / "ai-backups"' in source
    assert ' / "ai-workspaces"' in (ROOT / "cogs" / "ai_workspace.py").read_text(encoding="utf-8")


def test_ai_extension_is_loaded_only_when_gemini_is_configured():
    source = (ROOT / "bot.py").read_text(encoding="utf-8")
    assert 'if os.getenv("GEMINI_API_KEY", "").strip():' in source
    assert 'await self.load_extension("cogs.ai")' in source

    
def test_ai_channel_pause_and_wake_phrases_are_persistent_and_scoped():
    source = (ROOT / "cogs" / "ai.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    names = {
        node.name for node in module.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert {"ai_channel_muted", "set_ai_channel_muted", "can_control_ai_channel"} <= names
    assert 'f"ai_channel_muted:{int(channel_id)}"' in source
    assert '"fylith stfu"' in source
    assert 'normalized_control in ("fylith", "fylith ai")' in source
    assert "if ai_channel_muted(message.channel.id):\n        return" in source
