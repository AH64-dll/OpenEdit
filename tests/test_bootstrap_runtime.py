"""The installer must not accept a melt that crashes while rendering."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).parents[1] / 'scripts/bootstrap_runtime.py'
_SPEC = importlib.util.spec_from_file_location('bootstrap_runtime', _SCRIPT)
bootstrap = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bootstrap)


def test_third_party_plugin_modules_are_denied():
    assert bootstrap.MLT_REPOSITORY_DENY.split(':') == ['libmltladspa', 'libmltopenfx']


@pytest.mark.parametrize('code', [0xC0000005, -11])
def test_crashing_melt_is_rejected(monkeypatch, code):
    monkeypatch.setattr(bootstrap.subprocess, 'run',
                        lambda command, **_: subprocess.CompletedProcess(command, code, '', 'plugin crash'))
    with pytest.raises(RuntimeError, match='melt cannot render .*plugin crash'):
        bootstrap.check_melt_renders('melt', {})


def test_working_melt_is_accepted(monkeypatch):
    monkeypatch.setattr(bootstrap.subprocess, 'run',
                        lambda command, **_: subprocess.CompletedProcess(command, 0, '', ''))
    bootstrap.check_melt_renders('melt', {})
