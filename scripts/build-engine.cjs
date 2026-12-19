/**
 * Build the frozen Python backend before Electron packaging.
 *
 * electron-builder only copies dist/plumelens-engine into the app bundle; it
 * does not know when Python sources changed. This hook makes that dependency
 * explicit so a fresh DMG cannot accidentally contain an old backend.
 */
const { execFileSync } = require('child_process')
const { createHash } = require('node:crypto')
const fs = require('fs')
const path = require('path')

const repoRoot = path.resolve(__dirname, '..')
const engineBin = path.join(
  repoRoot,
  'dist',
  'plumelens-engine',
  process.platform === 'win32' ? 'plumelens-engine.exe' : 'plumelens-engine',
)
const specFile = path.join(repoRoot, 'scripts', 'plumelens-engine.spec')
const stampFile = path.join(repoRoot, 'dist', '.plumelens-engine-stamp.json')

function walkFiles(dir, predicate, out = []) {
  if (!fs.existsSync(dir)) return out
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      if (entry.name === '__pycache__' || entry.name === '.venv') continue
      walkFiles(full, predicate, out)
    } else if (entry.isFile() && predicate(full)) {
      out.push(full)
    }
  }
  return out
}

function sourceFiles() {
  return [
    ...walkFiles(path.join(repoRoot, 'engine'), (file) => file.endsWith('.py')),
    ...walkFiles(path.join(repoRoot, 'engine', 'data'), (file) =>
      /\.(npz|json|parquet)$/i.test(file),
    ),
    specFile,
    __filename,
    path.join(repoRoot, 'scripts', 'windows_runtime_policy.py'),
    path.join(repoRoot, 'scripts', 'setup-windows-amd.ps1'),
    path.join(repoRoot, 'pyproject.toml'),
    path.join(repoRoot, 'uv.lock'),
  ].filter((file) => fs.existsSync(file))
}

function currentPythonVersion() {
  try {
    const out = execFileSync(
      process.env.PLUMELENS_PYTHON || 'uv',
      process.env.PLUMELENS_PYTHON ? ['--version'] : ['run', 'python', '--version'],
      { cwd: repoRoot, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] },
    )
    return out.trim()
  } catch {
    return null
  }
}

function readBuildStamp() {
  if (!fs.existsSync(stampFile)) return null
  try {
    return JSON.parse(fs.readFileSync(stampFile, 'utf8'))
  } catch {
    return null
  }
}

function buildFingerprint() {
  // Deletions, preserved mtimes and switching to the AMD venv can all leave
  // the newest source timestamp older than a stale executable.
  const hash = createHash('sha256')
  hash.update(
    JSON.stringify([
      process.platform,
      process.arch,
      process.env.PLUMELENS_PYTHON,
      process.env.GPU_TARGET,
    ]),
  )
  for (const file of sourceFiles().sort()) {
    const digest = createHash('sha256').update(fs.readFileSync(file)).digest('hex')
    hash.update(JSON.stringify([path.relative(repoRoot, file), digest]))
  }
  return hash.digest('hex')
}

function hasFrozenRuntime() {
  return (
    fs.existsSync(engineBin) &&
    fs.statSync(engineBin).size > 0 &&
    fs.existsSync(path.join(path.dirname(engineBin), '_internal'))
  )
}

function buildEngine(fingerprint, pythonVersion) {
  console.log('[build-engine] rebuilding PyInstaller backend...')
  // A failed COLLECT must never leave the previous stamp on a partial runtime.
  fs.rmSync(stampFile, { force: true })
  execFileSync(
    process.env.PLUMELENS_PYTHON || 'uv',
    process.env.PLUMELENS_PYTHON
      ? ['-m', 'PyInstaller', 'scripts/plumelens-engine.spec', '--clean', '--noconfirm']
      : ['run', 'pyinstaller', 'scripts/plumelens-engine.spec', '--clean', '--noconfirm'],
    {
      cwd: repoRoot,
      stdio: 'inherit',
    },
  )
  if (!hasFrozenRuntime()) {
    throw new Error(`PyInstaller did not create ${engineBin}`)
  }
  if (buildFingerprint() !== fingerprint) {
    throw new Error('Backend sources changed during freezing. Run the build again.')
  }
  fs.writeFileSync(
    stampFile,
    JSON.stringify({ fingerprint, pythonVersion, builtAt: new Date().toISOString() }, null, 2),
    'utf8',
  )
  console.log('[build-engine] ready:', engineBin)
}

function ensureEngineFresh() {
  const force = process.env.PLUMELENS_FORCE_ENGINE_BUILD === '1'
  const fingerprint = buildFingerprint()
  const stamp = readBuildStamp()
  const pyVer = currentPythonVersion()
  // Windows CI removes the AMD SDK after freezing, before beforePack runs.
  const pythonChanged = pyVer && stamp?.pythonVersion !== pyVer
  if (force || !hasFrozenRuntime() || stamp?.fingerprint !== fingerprint || pythonChanged) {
    buildEngine(fingerprint, pyVer)
    return
  }
  console.log('[build-engine] frozen backend is up to date')
}

exports.sourceFiles = sourceFiles
exports.ensureEngineFresh = ensureEngineFresh
exports.default = async function () {
  ensureEngineFresh()
}

if (require.main === module) {
  ensureEngineFresh()
}
