import json
from pathlib import Path
from unittest.mock import patch

import pytest

import rimeup as r
import rimeup_squirrel as s


SUCCESS = """updating workspace.
dictionary 'rime_ice' is ready.
finished updating schemas: 4 success, 0 failure.
3 tasks ran: 3 success, 0 failure.
"""


def test_only_completed_workspace_deployments_count():
    assert s._completed(SUCCESS) == (4, 3, {"rime_ice"})
    assert s._completed("3 tasks ran: 3 success, 0 failure.") is None
    assert s._completed(SUCCESS + "updating workspace.") is None
    with pytest.raises(s.DeploymentError):
        s._completed(SUCCESS.replace("4 success, 0 failure", "3 success, 1 failure"))
    with pytest.raises(s.DeploymentError):
        s._completed(SUCCESS.replace("3 success, 0 failure", "2 success, 1 failure"))


def test_reload_requires_new_log_and_nonempty_artifacts(tmp_path, monkeypatch):
    log = tmp_path / "log"
    log.write_text(SUCCESS)
    monkeypatch.setattr(s, "LOG", log)
    monkeypatch.setattr(s, "preflight", lambda root: None)
    user = tmp_path / "user.yaml"
    user.write_text("var: {}")
    build = tmp_path / "build"
    build.mkdir()
    (build / "default.yaml").write_text("schema_list: [{schema: rime_ice}]")
    (build / "rime_ice.schema.yaml").write_text("schema: {}")
    table = build / "rime_ice.table.bin"
    table.write_bytes(b"table")
    with patch.object(s.subprocess, "run"), pytest.raises(s.DeploymentPending):
        s.deploy(tmp_path, timeout=0.01)

    def reload(*args, **kwargs):
        with log.open("a") as stream:
            stream.write(SUCCESS)
        user.write_text("var: {last_build_time: 2}")

    with patch.object(s.subprocess, "run", side_effect=reload) as run:
        s.deploy(tmp_path)
        assert run.call_args.args[0] == [str(s.BINARY), "--reload"]
        table.write_bytes(b"")
        with pytest.raises(s.DeploymentError, match="部署产物"):
            s.deploy(tmp_path)


@pytest.fixture
def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "preflight", lambda root: None)
    local, base, up, backup = [tmp_path / name for name in ("local", "base", "up", "backup")]
    name = "en_dicts/cn_en.txt"
    for root in (local, base, up):
        (root / "en_dicts").mkdir(parents=True)
        (root / name).write_text("x\tx\n")
    (up / name).write_text("x\tx\ny\ty\n")
    writes, expected = r.prepare_update([name], local, up, base, "incremental")
    return writes, expected, local, base, backup


def test_deployment_failure_restores_files_and_redeploys_old_version(batch):
    _, _, local, base, _ = batch
    seen = []

    def deploy(root):
        seen.append((Path(root) / "en_dicts/cn_en.txt").read_text())
        if len(seen) == 1:
            raise s.DeploymentError("failed")

    with patch.object(s, "deploy", side_effect=deploy), pytest.raises(s.DeploymentError):
        r.apply_transaction(*batch, deploy=True)
    assert seen == ["x\tx\ny\ty\n", "x\tx\n"]
    assert (base / "en_dicts/cn_en.txt").read_text() == seen[1]
    assert not (local / r.JOURNAL).exists()


@pytest.mark.parametrize("error", [s.DeploymentPending(), KeyboardInterrupt()])
def test_uncertain_deployment_waits_for_recovery(batch, error):
    _, _, local, base, _ = batch
    with patch.object(s, "deploy", side_effect=error), pytest.raises(s.DeploymentPending):
        r.apply_transaction(*batch, deploy=True)
    manifest = json.loads((local / r.JOURNAL / "manifest.json").read_text())
    assert manifest["deploy"] and manifest["status"] == "prepared"
    with patch.object(s, "deploy") as reload:
        assert r.recover_transaction(local, base)
        reload.assert_called_once_with(local)
    assert (local / "en_dicts/cn_en.txt").read_text() == "x\tx\n"


def test_check_no_deploy_and_no_changes_cannot_reload(batch):
    _, _, local, base, backup = batch
    up = local.parent / "up"
    args = ["--rime-dir", str(local), "--baseline-dir", str(base), "--backup-dir", str(backup),
            "--cache-dir", str(local.parent / "cache"), "--incremental"]
    with patch.object(r, "fetch_upstream", return_value=(str(up), None)), \
            patch.object(s, "is_live_directory", return_value=True), patch.object(s, "deploy") as deploy:
        assert r.main([*args, "--check"]) == 0
        assert r.main([*args, "--no-deploy"]) == 0
        assert r.main(args) == 0
        deploy.assert_not_called()


def test_cli_deploys_live_update_only(batch):
    _, _, local, base, backup = batch
    up = local.parent / "up"
    args = ["--rime-dir", str(local), "--baseline-dir", str(base), "--backup-dir", str(backup),
            "--cache-dir", str(local.parent / "cache"), "--incremental"]
    assert not s.is_live_directory(local)
    with patch.object(r, "fetch_upstream", return_value=(str(up), None)), \
            patch.object(s, "is_live_directory", return_value=True), patch.object(s, "deploy") as deploy:
        assert r.main(args) == 0
        deploy.assert_called_once_with(str(local))
