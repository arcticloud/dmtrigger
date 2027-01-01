"""What ships around the program: the install script, the unit, the container files and the ignore rules."""
from __future__ import annotations

import http.server
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
needs_sh = pytest.mark.skipif(not shutil.which("sh"), reason="needs a shell")
needs_git = pytest.mark.skipif(not (ROOT / ".git").exists() or not shutil.which("git"), reason="needs a git checkout")


def script(path: Path, text: str) -> None:
    path.write_text("#!/bin/sh\n" + text, encoding="utf-8", newline="\n")
    path.chmod(0o755)


def run_install(tools: Path, release: Path, account: str, **env: str) -> subprocess.CompletedProcess[str]:
    clean = {key: value for key, value in os.environ.items() if key != "DESTDIR"}
    return subprocess.run(["sh", "-c", 'cd "$1" && PATH="$PWD:$PATH" sh "$2" "$3"', "sh", tools.as_posix(),
                           (release / "deploy/install.sh").as_posix(), account],
                          capture_output=True, text=True, timeout=60, env={**clean, **env})


@pytest.fixture
def release(tmp_path):
    folder = tmp_path / "release"
    for name in ("src/pkg", "deploy", "accounts/new", "webui/dist"):
        (folder / name).mkdir(parents=True)
    for path in (ROOT / "deploy").iterdir():
        if path.is_file():                      # not the folder of the backup
            shutil.copy(path, folder / "deploy" / path.name)
    (folder / "src/pkg/new.py").write_text("", encoding="utf-8")
    (folder / "accounts/new/account.toml").write_text('name = "new"\n', encoding="utf-8")
    (folder / "webui/dist/index.html").write_text("panel", encoding="utf-8")
    return folder


# ---- install.sh: where the release lies ----
@pytest.fixture
def guarded(tmp_path):
    """Every command that could change the system only leaves a note and fails, so these tests are safe as root too."""
    tools = tmp_path / "guarded"
    tools.mkdir()
    for name in ("install", "cp", "mv", "rm", "systemctl"):
        script(tools / name, f"echo {name} >> touched\nexit 1\n")
    return tools


@needs_sh
def test_install_refuses_a_release_that_others_can_change(guarded, release):
    release.chmod(0o777)
    done = run_install(guarded, release, "new")
    assert done.returncode == 1 and not (guarded / "touched").exists()
    assert len(done.stderr.strip().splitlines()) == 1 and "only root" in done.stderr


@needs_sh
def test_install_goes_on_when_only_root_can_change_the_release(guarded, release):
    script(guarded / "find", "exit 0\n")                    # nothing is loose
    assert run_install(guarded, release, "new").returncode == 1
    assert (guarded / "touched").read_text(encoding="utf-8") == "install\n"


@needs_sh
def test_install_refuses_when_the_check_itself_fails(guarded, release):
    script(guarded / "find", "exit 1\n")
    assert run_install(guarded, release, "new").returncode != 0 and not (guarded / "touched").exists()


# ---- install.sh into a fake root ----
@pytest.fixture
def server(tmp_path):
    """A fake root and the tools. Windows has no POSIX modes, so there `find -perm` answers from the file `loose`."""
    root, tools = tmp_path / "root", tmp_path / "tools"
    secrets = root / "etc/dmtrigger/secrets/new"
    secrets.mkdir(parents=True)
    (root / "etc/systemd/system").mkdir(parents=True)
    for name in ("access_token", "app_secret", "verify_token"):
        (secrets / name).write_text("x", encoding="utf-8")
        (secrets / name).chmod(0o600)
    secrets.chmod(0o700)
    tools.mkdir()
    script(tools / "systemctl", 'echo "$*" >> calls\n')
    script(tools / "sleep", "")
    if os.name == "nt":
        script(tools / "find", 'case "$*" in *-perm*) [ ! -e loose ] || cat loose;; *) exec /usr/bin/find "$@";; esac\n')
    return root, tools


def loosen(tools: Path, path: Path, mode: int) -> None:
    path.chmod(mode)
    if os.name == "nt":
        (tools / "loose").write_text(path.as_posix() + "\n", encoding="utf-8")


@needs_sh
def test_install_copies_the_code_and_the_panel_and_restarts_every_account(server, release):
    root, tools = server
    old = root / "opt/dmtrigger/webui"
    old.mkdir(parents=True)
    (old / "stale.js").write_text("", encoding="utf-8")
    done = run_install(tools, release, "new", DESTDIR=root.as_posix())
    assert done.returncode == 0, done.stderr
    assert (root / "opt/dmtrigger/src/pkg/new.py").is_file() and (root / "etc/dmtrigger/new.toml").is_file()
    assert [path.name for path in old.iterdir()] == ["index.html"]
    assert 'static_dir = "/opt/dmtrigger/webui"' in done.stdout
    calls = (tools / "calls").read_text(encoding="utf-8").splitlines()
    assert calls == ["daemon-reload", "enable dmtrigger@new", "try-restart dmtrigger@*.service", "start dmtrigger@new",
                     "is-active dmtrigger@new"]


@needs_sh
def test_install_works_without_a_built_panel(server, release):
    root, tools = server
    shutil.rmtree(release / "webui")
    done = run_install(tools, release, "new", DESTDIR=root.as_posix())
    assert done.returncode == 0, done.stderr
    assert not (root / "opt/dmtrigger/webui").exists() and "static_dir" not in done.stdout


@needs_sh
@pytest.mark.parametrize("name", ["../x", "a/b", "New", "a b", ".", "a;b"])
def test_install_refuses_a_bad_account_name(server, release, name):
    root, tools = server
    done = run_install(tools, release, name, DESTDIR=root.as_posix())
    assert (done.returncode, done.stderr) == (1, "bad account name\n") and not (root / "opt").exists()


@needs_sh
@pytest.mark.parametrize(("name", "mode"), [(".", 0o755), ("app_secret", 0o640)])
def test_install_refuses_secrets_that_others_can_read(server, release, name, mode):
    root, tools = server
    loosen(tools, root / "etc/dmtrigger/secrets/new" / name, mode)
    done = run_install(tools, release, "new", DESTDIR=root.as_posix())
    assert done.returncode == 1 and "secrets/new" in done.stderr
    assert not (tools / "calls").exists()


# ---- unit, container, settings ----
def test_unit_description_names_the_product():
    unit = (ROOT / "deploy/dmtrigger@.service").read_text(encoding="utf-8")
    assert re.findall(r"^Description=(.*)$", unit, re.MULTILINE) == ["DM Trigger (%i)"]


def compose_service() -> str:
    return (ROOT / "compose.yaml").read_text(encoding="utf-8").split("\n  init:\n")[0]


def test_container_restarts_and_reports_its_health():
    lines = compose_service().splitlines()
    assert "    restart: unless-stopped" in lines and "    healthcheck:" in lines


@pytest.mark.parametrize(("status", "healthy"), [(200, True), (204, False), (503, False)])
def test_the_health_probe_wants_a_200(status, healthy):
    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(status)
            self.end_headers()

        def log_message(self, *args):
            pass

    probe = re.search(r"python, -c, \"(.+)\"\]", compose_service())[1]
    assert "127.0.0.1:8701/health" in probe
    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        # a proxy from the environment must not get the request
        done = subprocess.run([sys.executable, "-c", probe.replace("8701", str(server.server_port))], timeout=60,
                              capture_output=True, env={**os.environ, "http_proxy": "http://127.0.0.1:9"})
        server.shutdown()
    assert (done.returncode == 0) is healthy and asked == ["/health"]


def test_the_final_image_installs_only_the_wheel():
    final = (ROOT / "Dockerfile").read_text(encoding="utf-8").split("\nFROM ")[-1]
    assert re.findall(r"pip install.*", final) == ["pip install --no-cache-dir --no-index /tmp/wheel/*.whl \\"]


def test_no_graph_version_that_does_not_exist():
    wrong = "v27" + ".0"
    files = [path for folder in ("src", "docs", "tests", "examples", "deploy", "accounts", "public")
             for path in (ROOT / folder).rglob("*") if path.suffix in {".py", ".md", ".toml", ".json", ".sh", ".service"}]
    assert files and [str(path) for path in files if wrong in path.read_text(encoding="utf-8")] == []


@needs_git
def test_secrets_are_ignored_in_every_folder():
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=60)
    for path in ("sub/credentials/app_secret", ".env", "sub/.env.local", "a.pem", "sub/b.key", "owner-token",
                 "account.toml", "state/x", "run/x"):
        assert git("check-ignore", "-q", path).returncode == 0, path
    assert git("ls-files", "-ci", "--exclude-standard").stdout == ""
