import { readFileSync,writeFileSync,mkdirSync,existsSync } from 'node:fs';
import { dirname,join,resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { sha256,serializeInventory,argumentsOf,verifyMaterialInputs } from './license-common.mjs';
import {applyMaterialCache,applyPackageMaterialCache} from './license-materials.mjs';
import {androidBuildFormat,androidInventoryTarget} from './android-build-target.mjs';

/** @param {any} gradle @param {any} cargo @param {any} frontend @param {any[]} compilerMessages @param {string} profile */
export function mergeInventories(gradle,cargo,frontend,compilerMessages=[],profile='release') {
  const isUniversal=gradle.target?.triple==='universal';
  const inputs=Array.isArray(cargo)?cargo:[cargo];
  for(const input of [gradle,...inputs,frontend])if(input.schemaVersion!==1||!Array.isArray(input.entries)||!Array.isArray(input.texts))throw new Error('Invalid inventory schema');
  if(!['debug','release'].includes(profile)||gradle.target?.platform!=='android'||
    gradle.target.profile!==profile||frontend.target?.platform!=='frontend')throw new Error('Mismatched native inventory target/profile');
  const specs=isUniversal?androidBuildFormat('universal',profile).targets:[androidInventoryTarget(gradle.target.triple,profile)];
  const triples=specs.map(spec=>spec.triple);
  if(JSON.stringify(triples)!==JSON.stringify(inputs.map(input=>input.target?.triple))||
    inputs.some(input=>input.target.platform!=='android'||input.target.profile!==profile||input.target.triples!==undefined))throw new Error('Mismatched native inventory target/profile');
  if((isUniversal||gradle.target.abis!==undefined)&&
    JSON.stringify([...specs.map(spec=>spec.abi)].sort())!==JSON.stringify(Array.isArray(gradle.target.abis)?[...gradle.target.abis].sort():null))throw new Error('Native license target does not match the selected ABIs');
  const features=[...frontend.target.features].sort();
  if(inputs.some(input=>JSON.stringify([...input.target.features].sort())!==JSON.stringify(features)))throw new Error('Frontend/native inventory feature mismatch');
  if(isUniversal&&compilerMessages.length)throw new Error('Universal inventory cannot attribute unscoped compiler messages');
  const rows=[...inputs.flatMap(input=>input.entries.map(/** @param {any} entry */ entry=>isUniversal?{
    ...entry,evidence:entry.evidence.map(/** @param {any} evidence */ evidence=>({...evidence,targetTriple:input.target.triple})),
  }:entry)),...frontend.entries,...gradle.entries].map(/** @param {any} entry */ entry=>structuredClone(entry));
  for(const message of compilerMessages) {
    if(message.reason!=='compiler-artifact'||!message.package_id||!message.filenames?.length)continue;
    const generated=message.filenames.filter(/** @param {string} path */ path=>/\.(rlib|so|a|dll|dylib)$/.test(path));
    if(!generated.length||generated.some(/** @param {string} path */ path=>!existsSync(path)))continue;
    const row=rows.find(/** @param {any} row */ row=>row.ecosystem==='cargo'&&row.cargoPackageIdSha256===sha256(message.package_id));
    if(!row)continue;
    row.evidence.push({kind:'compiled',detail:'Compiler receipt observes code-generated outputs. Final linker/R8 retention is not inferred.',
      outputSha256:generated.map(/** @param {string} path */ path=>sha256(readFileSync(path))).sort(),targetKinds:message.target.kind,features:message.features});
  }
  const target=isUniversal?{platform:'android',triple:'universal',triples,profile,features}:inputs[0].target;
  return {schemaVersion:1,target,provenance:{kind:'android-packaged-license-inventory',
    inventories:[gradle.provenance,...inputs.map(input=>input.provenance),frontend.provenance],
    inputs:[{label:'gradle-inventory',sha256:sha256(JSON.stringify(gradle))},
      ...inputs.map(input=>({label:isUniversal?`cargo-inventory:${input.target.triple}`:'cargo-inventory',sha256:sha256(JSON.stringify(input))})),
      {label:'frontend-inventory',sha256:sha256(JSON.stringify(frontend))}]},
    entries:rows,texts:[...inputs.flatMap(input=>input.texts),...frontend.texts,...gradle.texts],
    gaps:[...inputs.flatMap(input=>input.gaps.map(/** @param {any} gap */ gap=>isUniversal?{...gap,targetTriple:input.target.triple}:gap)),...frontend.gaps,...gradle.gaps]};
}
if(process.argv[1]===fileURLToPath(import.meta.url)) {
  const args=argumentsOf(process.argv.slice(2));
  const gradle=args.gradle,cargo=args.cargo||process.env.ZNET_LICENSE_INVENTORY,frontend=args.frontend||process.env.ZNET_LICENSE_FRONTEND;
  if(!gradle||!cargo||!frontend||!args.output)throw new Error('--gradle, --cargo, --frontend and --output are required');
  const read=/** @param {string} path */ path=>JSON.parse(readFileSync(path,'utf8'));
  const messages=args['cargo-messages']?readFileSync(args['cargo-messages'],'utf8').split('\n').flatMap(line=>{try{return [JSON.parse(line)];}catch{return [];}}):[];
  const profile=args.profile||'release', gradleInventory=read(gradle);
  const cargoInventory=gradleInventory.target?.triple==='universal'
    ?androidBuildFormat('universal',profile).targets.map(target=>read(join(cargo,`${target.triple}.json`)))
    :read(cargo);
  let inventory=mergeInventories(gradleInventory,cargoInventory,read(frontend),messages,profile);
  verifyMaterialInputs(inventory,fileURLToPath(new URL('../',import.meta.url)),['resources/licenses/frontend-package-materials.json','resources/licenses/rust-package-materials.json']);
  if(args['materials-cache']){inventory=applyMaterialCache(inventory,read(args['materials-cache']));inventory.provenance.inputs.push({label:'resources/licenses/authoritative-materials.json',sha256:sha256(readFileSync(args['materials-cache']))});}
  const packageLabel='resources/licenses/android-package-materials.json';
  const packagePath=fileURLToPath(new URL(`../${packageLabel}`,import.meta.url));
  if(existsSync(packagePath)){
    inventory=applyPackageMaterialCache(inventory,read(packagePath));
    inventory.provenance.inputs.push({label:packageLabel,sha256:sha256(readFileSync(packagePath))});
  }
  mkdirSync(dirname(resolve(args.output)),{recursive:true});writeFileSync(args.output,serializeInventory(inventory));
  console.log(`Native packaged inventory: ${inventory.entries.length} records, ${inventory.gaps.length} explicit gaps`);
}
