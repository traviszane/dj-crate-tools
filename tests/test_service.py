import plistlib
import urllib.request

from crate import service


def test_install_writes_one_plist_and_loads_it(tmp_path):
    calls = []

    def run(*args):
        calls.append(args)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    home, project = tmp_path / "home", tmp_path / "proj"
    project.mkdir()
    path = service.install(project, 8771, home=home, run=run)
    assert path == home / "Library" / "LaunchAgents" / "com.ocdj.crate.plist"
    data = plistlib.loads(path.read_bytes())
    assert data["ProgramArguments"][1:] == ["app", "--no-browser", "--port", "8771"]
    assert data["WorkingDirectory"] == str(project) and data["RunAtLoad"] and data["KeepAlive"]
    assert data["StandardOutPath"].startswith(str(project / "private"))
    assert [c[0] for c in calls] == ["bootout", "bootstrap"]
    assert service.uninstall(home=home, run=run) and not path.exists()
    assert not service.uninstall(home=home, run=run)


def test_install_reports_launchctl_failure(tmp_path):
    def run(*args):
        return type("R", (), {"returncode": 5 if args[0] == "bootstrap" else 0, "stdout": "", "stderr": "nope"})()

    import pytest

    with pytest.raises(RuntimeError, match="nope"):
        service.install(tmp_path, home=tmp_path / "h", run=run)
