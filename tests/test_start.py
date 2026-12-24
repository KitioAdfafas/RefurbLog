import stat
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from refurblog import create_app
from refurblog.storage import load_secret_key


def test_makes_a_private_data_folder(tmp_path):
    create_app(tmp_path / "data")
    assert stat.S_IMODE((tmp_path / "data").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "data/secret_key").stat().st_mode) == 0o600


def test_data_folder_can_be_set_from_outside(tmp_path, monkeypatch):
    monkeypatch.setenv("REFURBLOG_DATA", str(tmp_path / "elsewhere"))
    create_app()
    assert (tmp_path / "elsewhere/secret_key").exists()


def test_blank_setting_means_the_normal_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("refurblog.DEFAULT_DATA_DIR", tmp_path / "normal")
    monkeypatch.setenv("REFURBLOG_DATA", "")
    create_app()
    assert (tmp_path / "normal/secret_key").exists()


def test_secret_key_stays_the_same(data_dir):
    assert create_app(data_dir).secret_key == create_app(data_dir).secret_key


def test_first_starts_at_the_same_moment_share_one_secret_key(data_dir):
    everyone_is_ready = Barrier(8)

    def start(_number):
        everyone_is_ready.wait()
        return load_secret_key(data_dir)

    with ThreadPoolExecutor(8) as pool:
        keys = set(pool.map(start, range(8)))
    assert keys == {(data_dir / "secret_key").read_text()}


def test_empty_secret_key_is_replaced(data_dir):
    (data_dir / "secret_key").write_text("")
    assert len(create_app(data_dir).secret_key) >= 32


@pytest.mark.parametrize("damaged", [b"\xff\xfe", b"\0" * 64, b"x"])
def test_damaged_secret_key_is_replaced(data_dir, damaged):
    (data_dir / "secret_key").write_bytes(damaged)
    key = create_app(data_dir).secret_key
    assert len(key) >= 32 and key.encode() != damaged
    assert create_app(data_dir).secret_key == key


def test_replaced_secret_key_is_private(data_dir):
    (data_dir / "secret_key").write_text("")
    (data_dir / "secret_key").chmod(0o644)
    create_app(data_dir)
    assert stat.S_IMODE((data_dir / "secret_key").stat().st_mode) == 0o600


def test_cookie_does_not_clash_with_other_apps_on_the_server(data_dir):
    assert create_app(data_dir).config["SESSION_COOKIE_NAME"] == "refurblog_session"


def test_unwritable_data_folder_is_explained(data_dir):
    data_dir.chmod(0o500)
    page = create_app(data_dir).test_client().get("/any/address")
    assert page.status_code == 503
    assert f"RefurbLog cannot write to its data folder: {data_dir}" in page.text


def test_data_folder_that_turns_read_only_is_explained(data_dir):
    create_app(data_dir)
    data_dir.chmod(0o500)
    page = create_app(data_dir).test_client().post("/any/address")
    assert page.status_code == 503
    assert "Give the user that runs RefurbLog write access to that folder" in page.text


def test_unreadable_secret_key_is_explained(data_dir):
    create_app(data_dir)
    (data_dir / "secret_key").chmod(0o000)
    page = create_app(data_dir).test_client().get("/")
    assert page.status_code == 503
    assert f"RefurbLog cannot write to its data folder: {data_dir}" in page.text
