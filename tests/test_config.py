import os

from crate.config import load_config

from conftest import REPO


def test_loads_repo_config():
    config = load_config(REPO / "config.toml")
    assert config.model.startswith("gemini-")
    assert config.ai["provider"] == "fake"
    assert config.section("vibes")["daily_request_cap"] == 50
    assert config.path("prompts") == REPO / "prompts"
    for name in ("buckets", "energy", "quality", "buylist"):
        assert config.settings(name), name


def test_repo_settings_files_have_the_owner_buckets():
    config = load_config(REPO / "config.toml")
    names = [b["name"] for b in config.settings("buckets")["bucket"]]
    assert names == ["House / Dance", "Hip-Hop / R&B", "Pop / Open Format", "Latin / Afro", "Rock / Indie",
                     "Electronic / Bass", "Chill / Downtempo", "Throwbacks / Classics"]
    q = config.settings("quality")["grades"]
    assert (q["transcode_below_khz"], q["true_above_khz"]) == (16.5, 19.0)


def test_app_config_env_and_relative_paths(project):
    config = load_config()
    assert config.root == project
    assert config.path("output") == project / "private" / "output"
    assert config.folders()["initial"] == project / "music" / "initial"


def test_private_local_toml_overrides(project):
    (project / "private" / "local.toml").write_text('[library]\nhq_folder = "/tmp/elsewhere"\n')
    assert str(load_config().folders()["hq"]) == "/tmp/elsewhere"
    assert load_config().section("library")["source"] == "xml"  # rest of the section kept


def test_app_provider_env_overrides(project, monkeypatch):
    monkeypatch.setenv("APP_PROVIDER", "gemini")
    assert load_config().provider == "gemini"


def test_dotenv_loaded_without_overriding_real_env(project, monkeypatch):
    (project / ".env").write_text("# comment\nTEMPLATE_TEST_A=from_file\nTEMPLATE_TEST_B='quoted'\n")
    monkeypatch.setenv("TEMPLATE_TEST_A", "from_env")
    monkeypatch.delenv("TEMPLATE_TEST_B", raising=False)
    load_config()
    assert os.environ["TEMPLATE_TEST_A"] == "from_env"
    assert os.environ["TEMPLATE_TEST_B"] == "quoted"
    monkeypatch.delenv("TEMPLATE_TEST_B")
