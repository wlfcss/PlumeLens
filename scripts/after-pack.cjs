/** Apply native branding without requiring Windows symbolic-link privileges. */
const fs = require('node:fs')
const path = require('node:path')

function verifyArtwork(resources, catalog) {
  const root = path.join(resources, 'species-artwork')
  const manifest = JSON.parse(fs.readFileSync(path.join(root, 'manifest.json'), 'utf8'))
  const notice = fs.readFileSync(path.join(root, 'THIRD_PARTY_ATTRIBUTIONS.md'), 'utf8')
  const attributed = new Set(
    Array.from(notice.matchAll(/`([a-z0-9_]+\.webp)`/g), (match) => match[1]),
  )
  const expected = new Set(Object.keys(catalog))
  const files = new Set(fs.readdirSync(root).filter((name) => name.endsWith('.webp')))
  if (!expected.size || manifest.count !== expected.size || manifest.failed_count !== 0) {
    throw new Error('Incomplete packaged artwork manifest')
  }
  for (const item of manifest.items) {
    // The original download and its optimized WebP can have different sizes.
    // Older manifests may have no byte count at all.
    const expectedBytes = item.optimized ? item.optimized.bytes : item.bytes
    const size = files.delete(item.file) && fs.statSync(path.join(root, item.file)).size
    if (
      !expected.delete(item.canonical_sci) ||
      !size ||
      (expectedBytes != null && size !== expectedBytes) ||
      item.attribution_status !== 'resolved' ||
      !item.license ||
      !attributed.has(item.file)
    ) {
      throw new Error(`Missing or inconsistent packaged artwork: ${item.canonical_sci}`)
    }
  }
  if (expected.size || files.size) throw new Error('Packaged artwork differs from the catalog')
}

exports.verifyArtwork = verifyArtwork

exports.default = async function (context) {
  const bundle =
    context.electronPlatformName === 'darwin'
      ? path.join(context.appOutDir, `${context.packager.appInfo.productFilename}.app`, 'Contents')
      : context.appOutDir
  const resourcesDir = path.join(
    bundle,
    context.electronPlatformName === 'darwin' ? 'Resources' : 'resources',
  )
  verifyArtwork(resourcesDir, require('../renderer/src/lib/species-catalog.json'))
  require('./collect-dependency-notices.cjs').collectDependencyNotices(
    path.join(__dirname, '..'),
    resourcesDir,
  )
  if (context.electronPlatformName === 'darwin') {
    return require('./codesign-mac.cjs').default(context)
  }
  if (context.electronPlatformName !== 'win32') return

  const { NtExecutable, NtExecutableResource, Resource, Data } = require('resedit')
  const info = context.packager.appInfo
  const executablePath = path.join(context.appOutDir, `${info.productFilename}.exe`)
  const executable = NtExecutable.from(fs.readFileSync(executablePath))
  const resources = NtExecutableResource.from(executable)
  const version = Resource.VersionInfo.fromEntries(resources.entries)[0]
  const parts = info.version.split('.').map((part) => parseInt(part, 10) || 0)
  version.setFileVersion(parts[0], parts[1], parts[2], 0, 1033)
  version.setProductVersion(parts[0], parts[1], parts[2], 0, 1033)
  version.setStringValues(
    { lang: 1033, codepage: 1200 },
    {
      ProductName: info.productName,
      FileDescription: info.productName,
      CompanyName: info.companyName || '',
      LegalCopyright: info.copyright,
      InternalName: info.productFilename,
      OriginalFilename: `${info.productFilename}.exe`,
    },
  )
  version.outputToResourceEntries(resources.entries)
  const icon = Data.IconFile.from(fs.readFileSync(path.join(__dirname, '..', 'build', 'icon.ico')))
  const groups = Resource.IconGroupEntry.fromEntries(resources.entries)
  for (const group of groups) {
    Resource.IconGroupEntry.replaceIconsForResource(
      resources.entries,
      group.id,
      group.lang,
      icon.icons.map((entry) => entry.data),
    )
  }
  resources.outputResource(executable)
  fs.writeFileSync(executablePath, Buffer.from(executable.generate()))
  console.log('[after-pack] Windows icon and version resources updated')
}
