"""Loads the vendored OMODA/Jaecoo protocol core (vendor/omoda_core) outside Home Assistant.

The core modules read their configuration from os.environ at IMPORT time and keep it in
module globals, and they import each other by bare name. So: set the environment first,
put the core dir on sys.path, import, then push any later changes (VIN discovered after
login, etc.) into the module globals via bind().
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

from .settings import ROOT, Settings

CORE_DIR = ROOT / "vendor" / "omoda_core"

_mods: SimpleNamespace | None = None


def _apply_env(s: Settings, vin: str) -> None:
    os.environ.update({
        "OMODA_BFF": s.bff,
        "TSP_HOST": s.tsp_host,
        "OMODA_TENANT_CODE": s.tenant_code,
        "OMODA_COUNTRY_ID": s.country_id,
        "OMODA_DEPT_ID": s.dept_id,
        "TSP_APP_ID": s.tsp_app_id,
        "OMODA_LANGUAGE": s.language,
        "CHANNEL_ID": s.channel_id,
        "OMODA_TOKEN_PATH": str(s.token_path),
        "OMODA_WAKE_STATE": str(s.data_dir / "wake_state.json"),
        # point the "piggyback taskId" file at a path that never exists, so the core
        # always mints a fresh taskId with the PIN (never reuses a stale file)
        "OMODA_TASKID_FILE": str(s.data_dir / "no-taskid-file"),
        "OMODA_MINT_TASKID": "1",
        "VIN": vin or "",
        "OMODA_PIN": s.pin,
        "OMODA_EMAIL": s.email,
    })
    os.environ.pop("TASKID", None)


def load(s: Settings, vin: str = "") -> SimpleNamespace:
    """Import the core once. Returns a namespace of the modules."""
    global _mods
    if _mods is not None:
        return _mods
    _apply_env(s, vin)
    core = str(CORE_DIR)
    if core not in sys.path:
        sys.path.insert(0, core)
    import omoda_auth  # noqa: E402  (bare-name imports: the core relies on sys.path)
    import omoda
    import tsp_sign
    import wake
    import commands
    import codes
    import probe
    import login_omoda
    import prova_token
    import cert_bundle

    _mods = SimpleNamespace(A=omoda_auth, omoda=omoda, S=tsp_sign, W=wake, CMD=commands,
                            CODES=codes, PROBE=probe, LOGIN=login_omoda, MINT=prova_token,
                            CERTS=cert_bundle)
    bind(s, vin)
    return _mods


def bind(s: Settings, vin: str) -> None:
    """Push config into the already-imported module globals (mirrors the sandbox)."""
    m = _mods
    if m is None:
        return
    os.environ["VIN"] = vin or ""
    m.W.VIN = m.CMD.VIN = m.PROBE.VIN = vin or ""
    m.W.TSP_HOST = m.CMD.TSP_HOST = s.tsp_host
    m.CMD.PIN = s.pin
    m.CMD.TASKID_FILE = os.environ["OMODA_TASKID_FILE"]
    m.W.WAKE_STATE = os.environ["OMODA_WAKE_STATE"]
    m.A.BFF = m.LOGIN.BFF = m.omoda.BFF = s.bff
    m.MINT.A.BFF = s.bff
    m.A.TENANT_CODE = m.omoda.TENANT_CODE = s.tenant_code
    m.A.COUNTRY_ID = m.omoda.COUNTRY_ID = s.country_id
