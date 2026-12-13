// Policy assertions over controlled workflow blocks; GitHub remains the YAML/expression executor.
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import test from 'node:test';
const read = name => readFileSync(new URL(`../.github/workflows/${name}`,import.meta.url),'utf8');
function job(source,id) {
  const result=source.match(new RegExp(`^  ${id}:\\n([\\s\\S]*?)(?=^  [a-z][a-z0-9-]*:|$(?![\\s\\S]))`,'m'));
  assert(result,`missing original check: ${id}`);
  return result[1];
}
const manual = {
  'android-debug-host.yml':['plan-android-apks','build-android-apk','aggregate-android-apks'],
  'android-unsigned-host.yml':['plan-android-apks','build-android-apk','aggregate-android-apks'],
  'ios-app-host.yml':['simulator-application','device-application'],
  'mobile-host.yml':['shared-android-target','shared-ios-target','ios-embedded-runtime','android-rust-host'],
  'native-documents.yml':['android-keystore-runtime','android-library','ios-unsigned-library'],
};
test('mobile checks preserve their events and identities, with explicit manual-only job admission',()=>{
  for(const [name,ids] of Object.entries(manual)) {
    const source=read(name);
    const events=source.match(/^on:\n([\s\S]*?)(?=^\S)/m)?.[1];
    assert(events,`${name}: missing event declaration`);
    for(const event of ['pull_request','push','workflow_dispatch'])assert.match(events,new RegExp(`^  ${event}:`,'m'));
    for(const id of ids) {
      const body=job(source,id);
      assert.match(body,/^    name: .+/m);
      if(id==='build-android-apk') {
        assert.match(body,/^    needs: plan-android-apks$/m);
        assert.match(body,/fromJSON\(needs\.plan-android-apks\.outputs\.matrix\)/);
      } else assert.doesNotMatch(body.match(/^    name: .+/m)[0],/matrix\./,'skipped checks must keep concrete names');
      assert.match(body,/^    if: github\.event_name == 'workflow_dispatch'$/m);
      assert.doesNotMatch(body,/continue-on-error:\s*true/);
    }
  }
  for(const target of ['simulator','device']) {
    assert.match(job(read('ios-app-host.yml'),`${target}-application`),new RegExp(`^    name: Complete iOS App \\(${target}, no signing identity\\)$`,'m'));
  }
  for(const [id,target] of [['shared-android-target','aarch64-linux-android'],['shared-ios-target','aarch64-apple-ios']]) {
    assert.match(job(read('mobile-host.yml'),id),new RegExp(`^    name: Shared Rust \\(${target}\\)$`,'m'));
  }
});
test('routine host policies and real desktop/browser gates remain executable and strict',()=>{
  for(const [name,id] of [['mobile-host.yml','embedded-runtime'],['native-documents.yml','jvm-policy'],['native-documents.yml','swift-policy']]) {
    const body=job(read(name),id);
    assert.match(body,/^    needs: change-scope$/m);
    assert.match(body,/^    if: needs\.change-scope\.outputs\.scope != 'docs'$/m);
    assert.doesNotMatch(body,/continue-on-error:\s*true/);
    assert.doesNotMatch(body,/sdkmanager|android-emulator-runner|xcodebuild|tauri (?:ios|android) build/);
  }
  const gate=job(read('ci.yml'),'ui-controls');
  assert.match(gate,/needs: \[change-scope, ui-browser\]/);
  assert.match(gate,/^    if: always\(\)$/m);
  assert.match(gate,/test "\$SCOPE_RESULT" = success/);
  assert.match(gate,/docs:skipped\|full:success\) exit 0/);
  assert.doesNotMatch(gate,/needs:.*(?:android|ios|mobile|native)/);
  const ci=read('ci.yml');
  for(const id of ['shared-client-core','product-composition','frontend','ui-browser','windows-client-core','windows-zero-dns-contract','download-contracts']) {
    const body=job(ci,id);
    assert.match(body,/^    needs: change-scope$/m);
    assert.match(body,/^    if: needs\.change-scope\.outputs\.scope != 'docs'$/m);
  }
});
test('formal Android signing and upload have separate owners, and promotion stays fail-closed',()=>{
  const source=read('release.yml');
  const plan=job(source,'plan-android-release'), build=job(source,'build-android-release');
  const aggregate=job(source,'aggregate-android-release'), publish=job(source,'publish');
  assert.match(plan,/needs: \[policy, prepare\]/);
  assert.match(plan,/--matrix all release/);
  assert.match(plan,/version-manifests\.mjs check "\$TAG_VERSION"/);
  for(const secret of ['ANDROID_KEYSTORE_BASE64','ANDROID_KEYSTORE_PASSWORD','ANDROID_KEY_ALIAS','ANDROID_KEY_PASSWORD']) {
    assert.match(plan,new RegExp('secrets\\.'+secret));
    assert.match(build,new RegExp('secrets\\.'+secret));
    assert.doesNotMatch(aggregate+publish,new RegExp('secrets\\.'+secret));
  }
  assert.match(build,/fromJSON\(needs\.plan-android-release\.outputs\.matrix\)/);
  assert.match(build,/ref: .*needs\.plan-android-release\.outputs\.core_commit/);
  assert.match(build,/targets: .*matrix\.rust_targets/);
  assert.match(build,/permissions:\n      contents: read/);
  assert.doesNotMatch(build,/gh release|GITHUB_ENV[^\n]*KEYSTORE/);
  assert.match(build,/build-android-release\.sh build --version[^\n]+\n      - name: Sign and verify final APK/);
  assert.match(build,/chmod 600 "\$ANDROID_KEYSTORE_PATH"/);
  assert.match(build,/Delete private signing state\n        if: always\(\)/);
  assert.match(build,/if: success\(\)[\s\S]*name: android-release-apk-/);
  const uploads=build.slice(build.indexOf('uses: actions/upload-artifact'));
  assert.doesNotMatch(uploads,/android-host-evidence|keystore|license-inventory\.actual/);
  assert.match(aggregate,/needs: \[plan-android-release, build-android-release\]/);
  assert.match(aggregate,/--kind release --version "\$TAG_VERSION"/);
  assert.match(aggregate,/draft-id[\s\S]+gh release upload[^\n]+--clobber/);
  assert.match(publish,/needs: \[build, aggregate-android-release\]/);
  for(const platform of ['windows-x86_64-nsis','darwin-aarch64','darwin-x86_64','linux-x86_64'])assert(publish.includes(platform));
  assert.match(publish,/check-draft-assets[\s\S]+gh release edit/);
  assert.match(publish,/--latest=false/);
  assert.doesNotMatch(plan+build+aggregate+publish,/continue-on-error:\s*true/);
});
