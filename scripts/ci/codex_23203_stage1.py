#!/usr/bin/env python3
"""Fork-only intermediate Stage1 evidence; not the project's normal CI gate."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

ROOT = Path.cwd()
OUT = Path(os.environ["RUNNER_TEMP"]) / "23203-stage1-results"
OUT.mkdir(parents=True, exist_ok=True)
SPEC = json.loads((ROOT / "scripts/ci/codex_23203_cases.json").read_text())
CASES = SPEC["cases"]
assert len(CASES) == len({(c["package"], c["name"]) for c in CASES}) == 12
assert sum(c["package"] == "solidcraft-doc" for c in CASES) == 7
assert sum(c["package"] == "solidcraft-engine" for c in CASES) == 5

def command(args):
    return subprocess.check_output(args, text=True).strip()

def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def write(name, value):
    (OUT / name).write_text(json.dumps(value, indent=2) + "\n")

def report(results, build_error=None):
    root = ET.Element("testsuites")
    for package in ("solidcraft-doc", "solidcraft-engine"):
        selected = [r for r in results if r["package"] == package]
        suite = ET.SubElement(root, "testsuite", name=package, tests=str(len(selected)), failures=str(sum(r["status"] == "failed" for r in selected)), skipped=str(sum(r["status"] == "not_run" for r in selected)))
        for r in selected:
            case = ET.SubElement(suite, "testcase", name=r["name"], classname=package, time=str(r.get("seconds", 0)))
            if r["status"] == "not_run":
                ET.SubElement(case, "skipped", message=r["reason"])
            elif r["status"] == "failed":
                ET.SubElement(case, "failure", message=r["reason"]).text = r.get("log", "")
            ET.SubElement(case, "system-out").text = r.get("log", "")
    if build_error:
        suite = ET.SubElement(root, "testsuite", name="build", tests="1", errors="1")
        case = ET.SubElement(suite, "testcase", name="focused-linux-library-build")
        ET.SubElement(case, "error", message=build_error)
    ET.ElementTree(root).write(OUT / "junit.xml", encoding="utf-8", xml_declaration=True)
    write("test-results.json", results)

results = [{**c, "status": "not_run", "executed_count": 0, "reason": "build not completed"} for c in CASES]
report(results)
try:
    assert command(["git", "rev-parse", SPEC["source_commit"] + "^"]) == SPEC["base"]
    assert command(["git", "rev-parse", SPEC["source_commit"] + "^{tree}"]) == SPEC["source_tree"]
    allowed = {".github/workflows/codex-23203-stage1-linux.yml", "scripts/ci/codex_23203_stage1.py", "scripts/ci/codex_23203_cases.json"}
    assert set(command(["git", "diff", "--name-only", SPEC["source_commit"], "HEAD"]).splitlines()) == allowed
    provenance = {
        "base": SPEC["base"], "source_tree": SPEC["source_tree"],
        "source_commit": SPEC["source_commit"],
        "workflow_commit": command(["git", "rev-parse", "HEAD"]),
        "workflow_tree": command(["git", "rev-parse", "HEAD^{tree}"]),
        "cargo": command(["cargo", "--version"]), "rustc": command(["rustc", "-Vv"]),
        "cargo_lock_sha256": sha("Cargo.lock"),
        "profile": "ci (unchanged)", "features": "normal defaults, selected Doc+Engine libraries; not whole-workspace feature unification",
        "run_id": os.environ["GITHUB_RUN_ID"], "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
        "repository": os.environ["GITHUB_REPOSITORY"], "runner_os": os.environ["RUNNER_OS"],
        "runner_arch": os.environ["RUNNER_ARCH"], "cases": CASES,
        "not_a_project_gate": True,
    }
    assert provenance["repository"] == "ConstantijnCrijnen/solidcraft"
    assert provenance["runner_os"] == "Linux" and "1.99.1" in provenance["rustc"]
    write("provenance.json", provenance)
    (OUT / "source.patch").write_text(command(["git", "diff", "--binary", SPEC["source_commit"] + "^", "HEAD^"]) + "\n")
    (OUT / "initial-meminfo.txt").write_text(Path("/proc/meminfo").read_text())
    (OUT / "initial-disk.txt").write_text(command(["df", "-h", ".", os.environ["RUNNER_TEMP"]]) + "\n")
    metadata = subprocess.check_output(["cargo", "metadata", "--locked", "--no-deps", "--format-version", "1"], text=True)
    (OUT / "cargo-metadata.json").write_text(metadata)
    ids = {p["id"]: p["name"] for p in json.loads(metadata)["packages"]}
    build = ["cargo", "test", "--locked", "--profile", "ci", "-p", "solidcraft-doc", "-p", "solidcraft-engine", "--lib", "--no-run", "--message-format=json-render-diagnostics"]
    write("build-command.json", build)
    print("Building only Doc + Engine libtests with normal defaults and ci profile", flush=True)
    start = time.monotonic()
    with (OUT / "build.jsonl").open("w") as stdout, (OUT / "build.stderr").open("w") as stderr:
        p = subprocess.Popen(["/usr/bin/time", "-v", "-o", str(OUT / "build-resource.txt"), *build], stdout=stdout, stderr=stderr, start_new_session=True)
        while p.poll() is None:
            if time.monotonic() - start > 7200:
                os.killpg(p.pid, signal.SIGTERM)
                try:
                    p.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid, signal.SIGKILL); p.wait()
                raise RuntimeError("focused library build exceeded two hours")
            time.sleep(20)
            print("Build running; elapsed seconds", round(time.monotonic() - start), flush=True)
    artifacts = {}
    diagnostics = []
    for line in (OUT / "build.jsonl").read_text().splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        package = ids.get(item.get("package_id"))
        if item.get("reason") == "compiler-artifact" and item.get("executable") and item.get("profile", {}).get("test") and item.get("target", {}).get("kind") == ["lib"] and package in {"solidcraft-doc", "solidcraft-engine"}:
            assert package not in artifacts
            artifacts[package] = {"path": item["executable"], "sha256": sha(item["executable"])}
        if item.get("reason") == "compiler-message" and item.get("message", {}).get("level") == "error":
            diagnostics.append(item["message"].get("rendered", ""))
    write("library-artifacts.json", artifacts)
    (OUT / "compiler-errors.txt").write_text("\n".join(diagnostics))
    if p.returncode != 0:
        print((OUT / "build.stderr").read_text()[-16000:], flush=True)
        print("\n".join(diagnostics)[-16000:], flush=True)
    build_error = None if p.returncode == 0 else f"Cargo libtest build exited {p.returncode}"
    for i, c in enumerate(CASES):
        r = results[i]
        package = c["package"]
        if package not in artifacts:
            r["reason"] = "no successfully built library test executable"
            continue
        binary = artifacts[package]["path"]
        listed = subprocess.check_output([binary, "--list", "--exact", c["name"], "--format", "terse"], text=True)
        (OUT / f"test-{i+1:02}-list.txt").write_text(listed)
        expected = f'{c["name"]}: test'
        if [line for line in listed.splitlines() if line.endswith(": test")] != [expected]:
            r.update(status="failed", reason="exact selected name was absent or duplicated", log=listed)
            report(results, build_error)
            continue
        start = time.monotonic()
        try:
            t = subprocess.run([binary, "--exact", c["name"], "--nocapture", "--test-threads=1"], text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
            log = t.stdout
            counts = re.search(r"test result: (ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored; (\d+) measured;", log)
            executed = int(counts[2]) + int(counts[3]) if counts else None
            passed = t.returncode == 0 and counts and counts[1] == "ok" and tuple(map(int, counts.group(2, 3, 4, 5))) == (1, 0, 0, 0)
            r.update(status="passed" if passed else "failed", executed_count=executed, exit_code=t.returncode, seconds=round(time.monotonic()-start, 6), reason="" if passed else "libtest did not report exactly 1 passed / 0 failed / 0 ignored / 0 measured", log=log)
        except subprocess.TimeoutExpired as e:
            log = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            r.update(status="failed", executed_count=None, seconds=round(time.monotonic()-start, 6), reason="exact case exceeded 300 seconds", log=log)
        (OUT / f"test-{i+1:02}.log").write_text(r["log"])
        print(package, c["name"], r["status"], "executed_count=", r["executed_count"], flush=True)
        report(results, build_error)
    report(results, build_error)
    assert not command(["git", "status", "--porcelain", "--untracked-files=no"]), "tracked source modified during tests"
    write("summary.json", {"passed": sum(r["status"] == "passed" for r in results), "failed": sum(r["status"] == "failed" for r in results), "not_run": sum(r["status"] == "not_run" for r in results), "expected": 12, "build_exit": p.returncode, "not_a_project_gate": True})
    if build_error or not all(r["status"] == "passed" and r["executed_count"] == 1 for r in results):
        sys.exit(1)
except Exception as e:
    report(results, str(e))
    write("runner-error.json", {"type": type(e).__name__, "message": str(e)})
    raise
