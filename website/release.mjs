import { readFileSync } from 'node:fs';
import { assetName, targets } from '../scripts/release.mjs';
import { parseVersion, readVersion, root } from '../scripts/version.mjs';

export function publishedVersion(release) {
  if (release.draft !== false || release.prerelease !== false || !release.tag_name?.startsWith('v')) {
    throw Error('官网需要已公开的正式 Release');
  }
  const version = release.tag_name.slice(1);
  parseVersion(version);
  if (version.includes('-')) throw Error('官网不能将 RC 作为稳定版');
  const required = [...Object.keys(targets).map(target => assetName(version, target)), 'SHA256SUMS.txt', 'LICENSE'];
  for (const name of required) {
    if (!release.assets?.some(asset => asset.name === name && asset.state === 'uploaded' && asset.size > 0)) {
      throw Error(`正式 Release 缺少可下载文件：${name}`);
    }
  }
  return version;
}

// Production builds use a snapshot of GitHub's latest stable release. Local builds stay offline.
export function websiteVersion(directory = root, releaseFile = process.env.WEBSITE_RELEASE_FILE) {
  return releaseFile
    ? publishedVersion(JSON.parse(readFileSync(releaseFile, 'utf8')))
    : readVersion(directory).version;
}
