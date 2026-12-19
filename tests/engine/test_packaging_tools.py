"""Exercise packaging checks against throwaway trees without freezing or signing."""

import hashlib
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from scripts.verify_windows_package import verify_package

ROOT = Path(__file__).resolve().parents[2]


def test_engine_cache_tracks_contents_deletions_and_interpreter(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(ROOT / "scripts/build-engine.cjs", scripts / "build-engine.cjs")
    subprocess.run(
        [
            "node",
            "-e",
            """
const fs = require('node:fs')
const assert = require('node:assert/strict')
const dir = 'dist/plumelens-engine'
const bin = dir + (process.platform === 'win32' ? '/plumelens-engine.exe' : '/plumelens-engine')
let builds = 0
let sdk = true
let fail = false
require('child_process').execFileSync = (_, args) => {
  if (!sdk) throw Error('SDK removed')
  if (args.includes('--version')) return 'Python 3.12'
  builds++
  fs.mkdirSync(dir + '/_internal', { recursive: true })
  fs.writeFileSync(bin, 'frozen')
  if (fail) throw Error('failed COLLECT')
}
const { ensureEngineFresh } = require('./scripts/build-engine.cjs')
delete process.env.PLUMELENS_FORCE_ENGINE_BUILD
process.env.PLUMELENS_PYTHON = 'venv-a'
fs.mkdirSync('engine')
fs.writeFileSync('engine/main.py', 'first')
fs.mkdirSync(dir, { recursive: true })
fs.writeFileSync(bin, 'unstamped')
ensureEngineFresh()
ensureEngineFresh()
assert.equal(builds, 1)
fs.writeFileSync('engine/main.py', 'other')
fs.utimesSync('engine/main.py', 0, 0)
ensureEngineFresh()
assert.equal(builds, 2)
fs.unlinkSync('engine/main.py')
ensureEngineFresh()
assert.equal(builds, 3)
process.env.PLUMELENS_PYTHON = 'venv-b'
ensureEngineFresh()
assert.equal(builds, 4)
sdk = false
ensureEngineFresh() // Windows CI deliberately deletes the AMD SDK before beforePack
sdk = true
fs.rmSync(dir + '/_internal', {recursive: true})
fail = true
assert.throws(ensureEngineFresh, /failed COLLECT/)
fail = false
ensureEngineFresh()
assert.equal(builds, 6)
""",
        ],
        cwd=tmp_path,
        check=True,
    )


def test_after_pack_checks_catalog_files_and_attribution(tmp_path: Path) -> None:
    subprocess.run(
        [
            "node",
            "-e",
            """
const assert = require('node:assert/strict')
const fs = require('node:fs')
const { verifyArtwork } = require('./scripts/after-pack.cjs')
const root = process.argv[1]
const dir = root + '/species-artwork/'
const item = {
  canonical_sci: 'A b', file: 'a_b.webp', attribution_status: 'resolved', license: 'CC0',
}
fs.mkdirSync(dir)
const writeManifest = () => fs.writeFileSync(
  dir + 'manifest.json', JSON.stringify({count: 1, failed_count: 0, items: [item]}),
)
writeManifest()
const check = () => verifyArtwork(root, {'A b': {}})
fs.writeFileSync(dir + 'a_b.webp', 'image')
fs.writeFileSync(dir + 'THIRD_PARTY_ATTRIBUTIONS.md', 'missing')
assert.throws(check, /artwork/)
fs.writeFileSync(dir + 'THIRD_PARTY_ATTRIBUTIONS.md', '`a_b.webp`')
check() // Historical entry without size information
item.bytes = 12
writeManifest()
assert.throws(check, /artwork/)
item.optimized = { bytes: 5 }
writeManifest()
check()
fs.writeFileSync(dir + 'a_b.webp', 'a different source')
assert.throws(check, /artwork/)
fs.writeFileSync(dir + 'a_b.webp', 'image')
fs.writeFileSync(dir + 'obsolete.webp', 'other')
assert.throws(check, /catalog/)
fs.unlinkSync(dir + 'a_b.webp')
assert.throws(check, /artwork/)
""",
            str(tmp_path),
        ],
        cwd=ROOT,
        check=True,
    )


def test_windows_verifies_packaged_manifest_even_with_trusted_copy(tmp_path: Path) -> None:
    package = tmp_path / "package"
    for name in (
        "PlumeLens.exe",
        "resources/plumelens-engine/plumelens-engine.exe",
        "resources/app.asar",
        "prepare-windows-gpu.cmd",
        "WINDOWS.md",
        "LICENSE",
        "resources/models/species/LICENSE.md",
        "resources/models/sample.onnx",
        "resources/species-artwork/manifest.json",
        "resources/species-artwork/THIRD_PARTY_ATTRIBUTIONS.md",
        "resources/third-party-notices/index.json",
    ):
        path = package / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    trusted = tmp_path / "trusted.json"
    asset = {"size": 1, "sha256": hashlib.sha256(b"x").hexdigest()}
    trusted.write_text(json.dumps({"assets": {"sample.onnx": asset}}))
    with pytest.raises(ValueError, match="manifest.json"):
        verify_package(package, None, False, trusted)
    packaged = package / "resources/models/manifest.json"
    packaged.write_text('{"assets": {}}')
    with pytest.raises(ValueError, match="trusted manifest"):
        verify_package(package, None, False, trusted)
    with pytest.raises(ValueError, match="invalid"):
        verify_package(package, None, False)
    shutil.copyfile(trusted, packaged)
    sdk = package / "resources/plumelens-engine/_internal/_rocm_sdk_core/bin"
    sdk.mkdir(parents=True)
    with pytest.raises(ValueError, match="AMD runtime"):
        verify_package(package, None, True, trusted)
    (sdk / "amd_comgr.dll").write_bytes(b"dll")
    archive = tmp_path / "package.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for file in package.rglob("*"):
            if file.is_file():
                bundle.write(file, file.relative_to(package))
    report = verify_package(package, archive, True, trusted)
    assert report["amd_runtime"]
    assert report["verified_models"] == 1
    assert report["verified_zip_files"] == report["files"]
    (package / "PlumeLens.exe").write_bytes(b"y")
    with pytest.raises(ValueError, match="ZIP byte mismatch"):
        verify_package(package, archive, False, trusted)
