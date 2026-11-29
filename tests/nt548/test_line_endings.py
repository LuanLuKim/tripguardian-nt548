"""Ops files are LF in every checkout (29/11: a Windows checkout rendered user_data.sh.tftpl with CRLF, the runner
with LF, so a deploy from the runner saw a new launch template and rebuilt both ASGs)."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LF_GLOBS = ["*.sh", "*.tftpl", "*.tf", "*.py", "*.yml", "*.yaml", "*.js"]
SCOPE = ["ops/nt548", ".github/workflows"]
USER_DATA_TF = ["ops/nt548/terraform/modules/app_asg/main.tf", "ops/nt548/terraform/bootstrap/main.tf"]


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def tracked():
    return [p for p in git("ls-files", "--", *SCOPE).splitlines() if any(Path(p).match(g) for g in LF_GLOBS)]


def test_gitattributes_forces_lf_on_ops_files():
    files = tracked()
    sample = {g: next(p for p in files if Path(p).match(g)) for g in LF_GLOBS if any(Path(p).match(g) for p in files)}
    assert set(sample) == set(LF_GLOBS)
    out = git("check-attr", "eol", "--", *sample.values())
    assert {line.rsplit(": ", 1)[-1] for line in out.splitlines()} == {"lf"}, out


def test_ops_files_have_no_crlf_in_the_working_tree():
    crlf = [p for p in tracked() if b"\r\n" in (ROOT / p).read_bytes()]
    assert crlf == []


def test_terraform_strips_cr_from_user_data():
    for tf in USER_DATA_TF:
        text = (ROOT / tf).read_text(encoding="utf-8")
        assert re.search(r'user_data\s*=\s*replace\(templatefile\(', text), tf
        assert re.search(r'\}\),\s*"\\r",\s*""\)', text), tf
