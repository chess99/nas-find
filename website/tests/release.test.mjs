import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { assetName, targets } from '../../scripts/release.mjs';
import { publishedVersion, websiteVersion } from '../release.mjs';

function release(version = '1.2.3') {
  return {
    tag_name: `v${version}`, draft: false, prerelease: false,
    assets: [...Object.keys(targets).map(target => assetName(version, target)), 'SHA256SUMS.txt', 'LICENSE']
      .map(name => ({ name, state: 'uploaded', size: 100 })),
  };
}

test('只有已公开、安装包与校验文件齐全的正式版能用于官网', () => {
  assert.equal(publishedVersion(release()), '1.2.3');
  for (const flags of [{ draft: true }, { prerelease: true }, { tag_name: '1.2.3' }, { tag_name: 'v1.2.4-rc.1' }]) {
    assert.throws(() => publishedVersion({ ...release(), ...flags }));
  }
  for (const asset of release().assets) {
    assert.throws(() => publishedVersion({ ...release(), assets: release().assets.filter(a => a.name !== asset.name) }), /缺少可下载文件/);
  }
  for (const override of [{ size: 0 }, { state: 'open' }, { name: 'NAS-Find_1.2.2_android.apk' }]) {
    const value = release();
    Object.assign(value.assets[0], override);
    assert.throws(() => publishedVersion(value), /缺少可下载文件/);
  }
});

test('官网维护构建仍选已发布版本，本地预览从统一版本文件读取，元数据失败时不回退', t => {
  const directory = mkdtempSync(join(tmpdir(), 'nas-find-website-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  writeFileSync(join(directory, 'version.json'), JSON.stringify({ version: '1.3.0-rc.1', androidVersionCode: 10 }));
  const file = join(directory, 'release.json');
  writeFileSync(file, JSON.stringify(release()));
  assert.equal(websiteVersion(directory, file), '1.2.3');
  assert.equal(websiteVersion(directory, ''), '1.3.0-rc.1');
  writeFileSync(file, 'invalid JSON');
  assert.throws(() => websiteVersion(directory, file));
  writeFileSync(file, JSON.stringify({ ...release(), assets: [] }));
  assert.throws(() => websiteVersion(directory, file), /缺少可下载文件/);
  assert.throws(() => websiteVersion(directory, join(directory, 'missing.json')));
});
