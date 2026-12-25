import tomllib
import os

from crate.config import load_config

from conftest import REPO


def test_loads_repo_config():
    config = load_config(REPO / "config.toml")
    assert config.model.startswith("gemini-")
    # The committed file, not the owner's private/local.toml, which may turn Gemini on.
    assert tomllib.loads((REPO / "config.toml").read_text())["ai"]["provider"] == "fake"
    assert config.section("vibes")["daily_request_cap"] == 50
    assert config.path("prompts") == REPO / "prompts"
    for name in ("buckets", "energy", "quality", "buylist"):
        assert config.settings(name), name


def test_repo_settings_files_have_the_owner_buckets():
    config = load_config(REPO / "config.toml")
    names = [b["name"] for b in config.settings("buckets")["bucket"]]
    assert names == ["House / Dance", "Techno / Trance", "Hip-Hop / R&B", "Pop / Open Format", "Latin / Afro", "Rock / Indie",
                     "Electronic / Bass", "Chill / Downtempo", "Throwbacks / Classics", "Holiday"]
    q = config.settings("quality")["grades"]
    assert (q["transcode_below_khz"], q["true_above_khz"]) == (16.5, 19.5)


def test_app_config_env_and_relative_paths(project):
    config = load_config()
    assert config.root == project
    assert config.path("output") == project / "private" / "output"
    assert config.folders()["main"] == project / "music" / "main"


def test_private_local_toml_overrides(project):
    (project / "private" / "local.toml").write_text('[library]\nhd_folder = "/tmp/elsewhere"\n')
    assert str(load_config().folders()["hd"]) == "/tmp/elsewhere"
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


def test_a_key_filled_in_later_is_picked_up(tmp_path, monkeypatch):
    import os

    from crate.config import load_env

    monkeypatch.delenv("SOME_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("SOME_KEY=\n")
    load_env(env)
    assert not os.environ.get("SOME_KEY")
    env.write_text("SOME_KEY='abc'\n")
    load_env(env)
    assert os.environ["SOME_KEY"] == "abc"
    env.write_text("SOME_KEY=other\n")
    load_env(env)
    assert os.environ["SOME_KEY"] == "abc"  # a value already set wins
    monkeypatch.delenv("SOME_KEY")
