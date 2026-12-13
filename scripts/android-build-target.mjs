import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';

const registry = JSON.parse(readFileSync(new URL('./android-build-targets.json', import.meta.url), 'utf8'));
const {targets, universal, minApi, ndkVersion, bindgenCliVersion} = registry;

/** Resolve a single Rust target, as before. Use androidBuildFormat for APKs. */
export function androidBuildTarget(name, profile = 'debug') {
  const target = Object.hasOwn(targets, name) ? targets[name] : null;
  if (!target || !['debug', 'release'].includes(profile) || (target.debugOnly && profile !== 'debug')) {
    throw new Error('Unsupported Android inventory target/profile');
  }
  const {ndkTriple, externalBindgen, debugOnly, ...spec} = target;
  return spec;
}

export function androidInventoryTarget(triple, profile) {
  const name = Object.keys(targets).find(key => targets[key].triple === triple);
  return androidBuildTarget(name, profile);
}

export function androidBuildFormat(name, profile = 'debug') {
  const names = name === 'universal' ? universal : [name];
  const entries = names.map(target => ({ name: target, ...androidBuildTarget(target, profile) }));
  return {format: name === 'universal' ? name : entries[0].abi, targets: entries};
}

/** Resolve the inventory label; the universal label must declare every triple. */
export function androidInventoryTargets(target, profile) {
  if (target.triple !== 'universal') {
    if (target.triples !== undefined) throw new Error('Unsupported Android inventory target/profile');
    return [androidInventoryTarget(target.triple, profile)];
  }
  const entries = androidBuildFormat('universal', profile).targets;
  if (JSON.stringify(target.triples) !== JSON.stringify(entries.map(entry => entry.triple))) {
    throw new Error('Unsupported Android inventory target/profile: universal triples mismatch');
  }
  return entries;
}

function matrix(selection, profile) {
  const formats = [...universal, 'universal'].map(name => ({name, ...androidBuildFormat(name, profile)}));
  const selected = selection === 'all' ? formats : formats.filter(entry => entry.format === selection);
  if (!selected.length) throw new Error('Unsupported Android CI APK format');
  return {
    include: selected.map(({name, format, targets}) => ({format, target: name, rust_targets: targets.map(t => t.triple).join(',')})),
  };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const [command = 'aarch64', name, profile] = process.argv.slice(2);
  if (command === '--matrix') {
    console.log(JSON.stringify(matrix(name, profile)));
  } else if (command === '--format') {
    console.log(JSON.stringify(androidBuildFormat(name, profile)));
  } else if (command === '--build-rows') {
    for (const t of androidBuildFormat(name, profile).targets) console.log(`${t.name} ${t.triple} ${t.abi} ${t.gradleArch}`);
  } else if (command === '--ndk-rows') {
    for (const t of Object.values(targets)) console.log(`${t.triple} ${t.ndkTriple}${minApi}`);
  } else if (command === '--ndk-version') {
    console.log(ndkVersion);
  } else if (command === '--bindgen-version') {
    const entries = androidBuildFormat(name, profile).targets;
    if (entries.some(t => targets[t.name].externalBindgen)) console.log(bindgenCliVersion);
  } else {
    // Legacy single-target stdout contract; universal emits one row per ABI.
    for (const t of androidBuildFormat(command, name).targets) console.log(`${t.triple} ${t.abi} ${t.gradleArch}`);
  }
}
