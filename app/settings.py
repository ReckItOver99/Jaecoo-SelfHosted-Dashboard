"""Runtime settings, read from environment / a local .env file.

All state (token, certs, database, session secret) lives in DATA_DIR, outside the
project tree, so nothing sensitive ends up next to the code.
"""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env_file(ROOT / ".env")


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except ValueError:
        return default


def _env_bool(key: str, default: bool) -> bool:
    v = _env(key, "1" if default else "0").lower()
    return v in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    # account
    email: str = field(default_factory=lambda: _env("JAECOO_EMAIL"))
    pin: str = field(default_factory=lambda: _env("JAECOO_PIN"))
    vin: str = field(default_factory=lambda: _env("JAECOO_VIN"))  # optional, auto-discovered

    # region (defaults = Europe/UK)
    bff: str = field(default_factory=lambda: _env("OMODA_BFF", "https://legend-oj.omodaauto.nl/api"))
    tsp_host: str = field(default_factory=lambda: _env("TSP_HOST", "https://tspconsole-eu.cheryinternational.com"))
    mqtt_host: str = field(default_factory=lambda: _env("MQTT_HOST", "tspemqx-app-eu.cheryinternational.com"))
    mqtt_port: int = field(default_factory=lambda: _env_int("MQTT_PORT", 8083))
    tenant_code: str = field(default_factory=lambda: _env("OMODA_TENANT_CODE", "300006"))
    country_id: str = field(default_factory=lambda: _env("OMODA_COUNTRY_ID", "1"))
    dept_id: str = field(default_factory=lambda: _env("OMODA_DEPT_ID", "44"))
    tsp_app_id: str = field(default_factory=lambda: _env("TSP_APP_ID", "eu-1"))
    language: str = field(default_factory=lambda: _env("OMODA_LANGUAGE", "en-GB"))
    channel_id: str = field(default_factory=lambda: _env("CHANNEL_ID", "1"))

    # web server
    host: str = field(default_factory=lambda: _env("WEB_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _env_int("WEB_PORT", 8765))
    web_password: str = field(default_factory=lambda: _env("WEB_PASSWORD"))
    session_hours: int = field(default_factory=lambda: _env_int("WEB_SESSION_HOURS", 24 * 7))

    # behaviour
    mqtt_enabled: bool = field(default_factory=lambda: _env_bool("MQTT_ENABLED", True))
    poll_enabled: bool = field(default_factory=lambda: _env_bool("POLL_ENABLED", True))
    # Read-only cloud reads: never wake the car. Parked = slow, driving/charging = fast.
    poll_parked_s: int = field(default_factory=lambda: max(60, _env_int("POLL_PARKED_SECONDS", 300)))
    poll_active_s: int = field(default_factory=lambda: max(30, _env_int("POLL_ACTIVE_SECONDS", 60)))
    battery_kwh: float = field(default_factory=lambda: _env_float("BATTERY_KWH", 18.3))
    # The car's fuel reading: "percent" (Jaecoo 7), "litres" (Omoda 9) or "auto" (by model)
    fuel_unit: str = field(default_factory=lambda: _env("FUEL_UNIT", "auto").lower())
    fuel_tank_l: float = field(default_factory=lambda: _env_float("FUEL_TANK_L", 60.0))
    distance_unit: str = field(default_factory=lambda: _env("DISTANCE_UNIT", "mi"))  # "km" or "mi"

    data_dir: Path = field(default_factory=lambda: Path(
        _env("JAECOO_DATA_DIR") or (Path.home() / ".jaecoo_web")))

    @property
    def token_path(self) -> Path:
        return self.data_dir / "token.json"

    @property
    def certs_dir(self) -> Path:
        return self.data_dir / "certs"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "jaecoo.db"

    @property
    def state_path(self) -> Path:
        return self.data_dir / "vehicle.json"

    def session_secret(self) -> bytes:
        """Per-install random key for signing the web session cookie."""
        p = self.data_dir / "session.key"
        if p.is_file():
            return p.read_bytes()
        key = secrets.token_bytes(32)
        p.write_bytes(key)
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
        return key


def load() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.certs_dir.mkdir(parents=True, exist_ok=True)
    return s
