import json
from pathlib import Path

import pytest

from research.smr1_v11_shadow import load_config


CONFIG = Path("research/configs/smr1_v11_xauusd_m5_m1.json")


def test_m1_shadow_runner_config_is_paper_only_and_preserves_risk_caps():
    config = load_config(CONFIG)
    assert config["shadow_engine"]["interval"] == "1m"
    assert config["execution_mode"] == "paper_only"
    assert config["simulation_only"] is True
    assert config["live_trading_enabled"] is False
    assert config["risk"]["max_risk_fraction"] == "0.005"
    assert config["risk"]["daily_loss_halt_fraction"] == "0.015"
    assert config["risk"]["aggregate_risk_fraction"] == "0.01"
    assert config["blocked_sessions"] == ["london"]


def test_runner_rejects_live_execution_even_if_other_fields_look_safe(tmp_path):
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    config["live_trading_enabled"] = True
    path = tmp_path / "unsafe.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ValueError, match="Live trading"):
        load_config(path)


def test_runner_rejects_non_m1_engine(tmp_path):
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    config["shadow_engine"]["interval"] = "15m"
    path = tmp_path / "wrong-interval.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ValueError, match="M1 bars"):
        load_config(path)
