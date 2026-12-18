// Expo 54's pinned Metro expects image-size 1's file-path overload.
// Keep the security update and use image-size 2's supported file API instead.
const fs = require('node:fs');
const path = require('node:path');

const metroDir = path.dirname(require.resolve('metro'));
const metadata = JSON.parse(fs.readFileSync(path.join(metroDir, '..', 'package.json'), 'utf8'));
if (metadata.version !== '0.83.3') {
  throw new Error('Metro version changed; review the image-size compatibility patch.');
}
const assetPath = path.join(metroDir, 'Assets.js');
const oldImport = 'var _imageSize = _interopRequireDefault(require("image-size"));';
const oldBlock = [
  '  const isImageInput = assetInfo.files[0].includes(".zip/")',
  '    ? _fs.default.readFileSync(assetInfo.files[0])',
  '    : assetInfo.files[0];',
  '  const dimensions = isImage ? (0, _imageSize.default)(isImageInput) : null;',
].join('\n');
const patchedImport = oldImport + '\nvar _imageSizeFromFile = require("image-size/fromFile");';
const patchedBlock = [
  '  const dimensions = !isImage',
  '    ? null',
  '    : assetInfo.files[0].includes(".zip/")',
  '      ? (0, _imageSize.default)(_fs.default.readFileSync(assetInfo.files[0]))',
  '      : await (0, _imageSizeFromFile.imageSizeFromFile)(assetInfo.files[0]);',
].join('\n');

const source = fs.readFileSync(assetPath, 'utf8');
if (!source.includes(patchedImport) || !source.includes(patchedBlock)) {
  if (source.split(oldImport).length !== 2 || source.split(oldBlock).length !== 2) {
    throw new Error('Expected Metro asset code changed; refusing to patch an unknown file.');
  }
  fs.writeFileSync(assetPath, source.replace(oldImport, patchedImport).replace(oldBlock, patchedBlock));
}
