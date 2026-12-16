"""SettingsScreen (spec §K/M10): Save writes non-secret fields to .env and
the Anthropic key to the keyring - never the other way around. Everything
here is restart-required (see settings.py's module docstring), so these
tests only check what gets written, not any live reconfiguration."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel

from qat.config import Settings
from qat.presentation import settings as settings_module
from qat.presentation.runtime import Runtime
from qat.presentation.settings import SettingsScreen


def _build_screen(qtbot) -> SettingsScreen:
    runtime = Runtime.build_demo(settings=Settings(_env_file=None))
    screen = SettingsScreen(runtime)
    qtbot.addWidget(screen)
    return screen


def test_fields_are_pre_filled_from_current_settings(qtbot):
    screen = _build_screen(qtbot)

    assert screen.market_combo.currentText() == "ASX"
    assert screen.category_combo.currentText() == "curated"
    assert screen.local_base_url_input.text() == "http://localhost:1234/v1"
    assert screen.anthropic_key_input.text() == ""  # write-only, never pre-filled


def test_sensitive_warning_only_shows_for_anthropic(qtbot):
    screen = _build_screen(qtbot)
    screen.show()
    qtbot.waitExposed(screen)

    assert not screen.sensitive_warning.isVisible()
    screen.sensitive_provider.setCurrentText("Anthropic")
    assert screen.sensitive_warning.isVisible()
    screen.sensitive_provider.setCurrentText("Local (LM Studio)")
    assert not screen.sensitive_warning.isVisible()


def test_save_writes_expected_non_secret_env_updates(qtbot, monkeypatch):
    screen = _build_screen(qtbot)
    captured: dict[str, str] = {}
    monkeypatch.setattr(
        settings_module.env_file,
        "update_env_file",
        lambda updates, path=None: captured.update(updates),
    )
    monkeypatch.setattr(settings_module.security, "set_secret", lambda name, value: None)

    screen.market_combo.setCurrentText("ASX")
    screen.max_symbols_input.setValue(7)
    screen._on_save_clicked()

    assert captured["QAT_MARKET"] == "ASX"
    assert captured["QAT_WATCHLIST_MAX_SYMBOLS"] == "7"
    assert "Restart" in screen.status_label.text()


def test_save_never_puts_the_anthropic_key_in_the_env_updates(qtbot, monkeypatch):
    screen = _build_screen(qtbot)
    captured: dict[str, str] = {}
    monkeypatch.setattr(
        settings_module.env_file,
        "update_env_file",
        lambda updates, path=None: captured.update(updates),
    )
    secret_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        settings_module.security,
        "set_secret",
        lambda name, value: secret_calls.append((name, value)),
    )

    screen.anthropic_key_input.setText("sk-super-secret")
    screen._on_save_clicked()

    assert secret_calls == [("ANTHROPIC_API_KEY", "sk-super-secret")]
    assert "sk-super-secret" not in captured.values()
    assert screen.anthropic_key_input.text() == ""  # cleared after save


def test_save_without_a_key_never_calls_set_secret(qtbot, monkeypatch):
    screen = _build_screen(qtbot)
    monkeypatch.setattr(
        settings_module.env_file, "update_env_file", lambda updates, path=None: None
    )
    secret_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        settings_module.security,
        "set_secret",
        lambda name, value: secret_calls.append((name, value)),
    )

    screen._on_save_clicked()  # anthropic_key_input left blank

    assert secret_calls == []


# --- Build provenance (M27b tooling) --------------------------------------


def test_the_screen_shows_which_build_is_running(qtbot):
    """ "Am I running the latest?" is the question asked before trusting
    anything else on this screen. The install sat on M26 while the repository
    was four milestones ahead, and nothing in the app could have said so."""
    from qat.version import build_info

    screen = _build_screen(qtbot)
    group = screen._build_group()
    labels = [child.text() for child in group.findChildren(QLabel)]
    info = build_info()

    assert info.milestone in labels
    assert info.commit in labels
    assert info.source in labels


def test_a_dirty_build_is_called_out(qtbot, monkeypatch):
    """A build made from uncommitted changes cannot be reproduced from the
    commit it names, and the operator should see that rather than trust it."""
    from qat.version import BuildInfo

    monkeypatch.setattr(
        settings_module,
        "build_info",
        lambda: BuildInfo(
            milestone="M27a", commit="db4a8e3-dirty", built_at="2026-07-30", source="packaged"
        ),
    )
    screen = _build_screen(qtbot)

    # Held in a local: an unparented QGroupBox is collected the moment the
    # expression ends, taking its children's C++ objects with it.
    group = screen._build_group()
    text = " ".join(child.text() for child in group.findChildren(QLabel))

    assert "uncommitted changes" in text


def test_flex_settings_saves_to_keyring_and_tests_without_a_write(qtbot, monkeypatch):
    import asyncio
    import json

    from qat.data import flex_reporting
    from qat.presentation import flex_settings

    runtime = Runtime.build_demo(settings=Settings(_env_file=None, ibkr_account_id="DU123"))
    screen = SettingsScreen(runtime)
    qtbot.addWidget(screen)
    vault = {}
    checks = []
    monkeypatch.setattr(flex_reporting, "set_secret", lambda key, value: vault.update({key: value}))
    monkeypatch.setattr(flex_reporting, "get_secret", vault.get)
    monkeypatch.setattr(
        settings_module.env_file,
        "update_env_file",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("Flex settings touched .env")),
    )

    async def verify(config, account, *, stop):
        checks.append((config.token, config.query_id, config.timezone, account, dict(vault)))

    monkeypatch.setattr(flex_settings, "test_flex_query", verify)
    panel = screen.findChild(flex_settings.FlexSettingsPanel)
    panel.token.setText("123456789")
    panel.query_id.setText("1234")
    panel.timezone.setText("Australia/Sydney")

    async def test_button():
        panel.test_button.click()
        await asyncio.sleep(0)

    asyncio.run(test_button())
    assert checks == [("123456789", "1234", "Australia/Sydney", "DU123", {})]
    assert "verified" in panel.status.text()
    panel.save_button.click()
    assert json.loads(vault["IBKR_FLEX_CONFIG"]) == {
        "token": "123456789",
        "query_id": "1234",
        "timezone": "Australia/Sydney",
    }
    assert not panel.token.text()
