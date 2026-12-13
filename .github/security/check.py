"""Offline release checks. Run with python -I -S, from a clean Git checkout."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import quote

REPO = 'superpowers'
URL = 'https://github.com/chizhikovnikita/' + REPO
ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / 'docs/security'
LOCK = 'tests/brainstorm-server/package-lock.json'
MANIFEST = '.codex-plugin/plugin.json'
EXPECTED_ID = 'superpowers'
BUNDLED = {}

def require(condition, message):
    if not condition:
        raise SystemExit(message)

def read(name):
    return (ROOT / name).read_text(encoding='utf-8')

def check_policy():
    manifest = json.loads(read(MANIFEST))
    require(manifest['repository'] == URL, 'Unexpected source repository')
    require(manifest.get('id', manifest.get('name')) == EXPECTED_ID, 'Unexpected plugin ID')
    require(URL in read('README.md'), 'Check the fork installation link')
    for path in (ROOT / '.github/workflows').glob('*.y*ml'):
        workflow = path.read_text(encoding='utf-8')
        require('pull_request_target' not in workflow, 'Review workflow privileges')
        for action in re.findall(r'^\s*-?\s*uses:\s*(\S+)', workflow, re.M):
            require(re.fullmatch(r'actions/(checkout|setup-node)@[0-9a-f]{40}', action),
                    'Review and pin every new Action')
    for path in ('.agents/plugins/marketplace.json', '.claude-plugin/marketplace.json'):
        catalog = json.loads(read(path))
        require(catalog['name'] == 'chizhikovnikita-superpowers', 'Check marketplace identity')
        require(catalog['plugins'][0]['source'] in ('./', {'source':'local','path':'./'}), 'Only a local plugin source is expected')
    require('superpowers-visual-brainstorming-logo.png' not in read('skills/brainstorming/scripts/server.cjs'), 'Check external assets')
    if not LOCK or '/' in LOCK:
        require(not (ROOT/'package.json').exists() or not any(json.loads(read('package.json')).get(k) for k in ('dependencies','devDependencies','optionalDependencies','scripts')), 'Review new root packages and scripts')
    return manifest

def inventory(manifest):
    components, edges, names = [], [], {}
    product = {'type':'application', 'name':REPO, 'version':manifest['version'],
               'bom-ref':'root', 'externalReferences':[{'type':'vcs','url':URL}]}
    if LOCK:
        lock = json.loads(read(LOCK))
        package = json.loads(read(Path(LOCK).with_name('package.json')))
        require(not set(package.get('scripts', {})) & {'postinstall','preinstall','install','prepare','prepublish','preprepare','postprepare'}, 'Review lifecycle scripts')
        require(lock['lockfileVersion'] == 3, 'Review lockfile format')
        pkgs = lock['packages']
        for field in ('dependencies','devDependencies','optionalDependencies'):
            direct = package.get(field, {})
            require(direct == pkgs[''].get(field, {}), 'Manifest and lockfile disagree')
            for name, version in direct.items():
                require(pkgs['node_modules/'+name]['version'] == version, 'Pin direct dependencies')
        for key, entry in pkgs.items():
            if not key:
                continue
            name = key.split('node_modules/')[-1]
            require(entry.get('resolved','').startswith('https://registry.npmjs.org/'+name+'/-/'),
                    'Review nonstandard package source')
            require(not entry.get('hasInstallScript') or name in ('esbuild','fsevents'), 'Review new install scripts')
            integrity = entry.get('integrity','')
            require(re.fullmatch(r'sha512-[A-Za-z0-9+/]{86}==',integrity), 'Missing SHA-512')
            raw = base64.b64decode(integrity[7:], validate=True)
            require(len(raw)==64, 'Invalid SHA-512')
            identifier = 'pkg:npm/'+quote(name,safe='/')+'@'+entry['version']
            names[key]=identifier
            component = {'type':'library','name':name.split('/')[-1],'version':entry['version'],
                         'bom-ref':key,'purl':identifier,'hashes':[{'alg':'SHA-512','content':raw.hex()}],
                         'properties':[{'name':'npm:hasInstallScript','value':str(bool(entry.get('hasInstallScript'))).lower()},
                                       {'name':'npm:optional','value':str(bool(entry.get('optional'))).lower()}]}
            if name.startswith('@'):
                component['group']=name.split('/')[0]
            components.append(component)
        for key,entry in pkgs.items():
            refs=[]
            deps = set(entry.get('dependencies',{})) | set(entry.get('optionalDependencies',{}))
            if not key:
                deps |= set(entry.get('devDependencies',{}))
            for name in sorted(deps):
                parent = key
                while parent and parent+'/node_modules/'+name not in names:
                    parent = parent.rpartition('node_modules/')[0].rstrip('/')
                found = (parent+'/' if parent else '')+'node_modules/'+name
                require(found in names, 'Missing transitive package')
                refs.append(found)
            edges.append({'ref':key or 'root','dependsOn':refs})
    else:
        edges.append({'ref':'root','dependsOn':[]})
    for name, version in BUNDLED.items():
        comp={'type':'library','name':name,'bom-ref':'embedded/'+name}
        if version:
            comp['version']=version
        components.append(comp)
        edges[0]['dependsOn'].append(comp['bom-ref'])
    return {'bomFormat':'CycloneDX','specVersion':'1.5','version':1,'metadata':{'component':product},
            'components':components,'dependencies':edges}

def checksums():
    # Сравниваем байты поставки, включая скрипты, хуки и инструкции агентов.
    data = subprocess.check_output(['git','-c','core.hooksPath=NUL','-C',str(ROOT),
                                    'ls-files','-z','--cached','--others','--exclude-standard'])
    result=[]
    require(not any(c in data for c in (b'\n', b'\r')), 'Unsupported newline in path')
    tracked = set(data.decode('utf-8').rstrip('\0').split('\0'))
    # Новые вложенные манифесты не должны незаметно выпадать из SBOM.
    allowed = {LOCK, Path(LOCK).with_name('package.json').as_posix()} if LOCK else set()
    if REPO == 'superpowers':
        allowed.add('package.json')
    metadata = {'package.json','package-lock.json','npm-shrinkwrap.json','pnpm-lock.yaml',
                'yarn.lock','bun.lock','bun.lockb','.npmrc','.gitmodules'}
    require({n for n in tracked if Path(n).name in metadata} == allowed, 'Review new dependency inputs')
    for name in sorted(tracked):
        if name.startswith('docs/security/') and (name.endswith('.md') or name in (
                'docs/security/SHA256SUMS', 'docs/security/sbom/bom.cdx.json')):
            continue
        path = ROOT / name
        require(not path.is_symlink() and path.resolve().is_relative_to(ROOT) and path.is_file(),
                'Unexpected file type, submodule or missing input')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        result.append(digest+'  '+name+'\n')
    return ''.join(result)

if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--refresh',action='store_true',help='Only after independent review')
    options=parser.parse_args()
    outputs={'sbom/bom.cdx.json':json.dumps(inventory(check_policy()),ensure_ascii=False,indent=2)+'\n',
             'SHA256SUMS':checksums()}
    for name,text in outputs.items():
        dest=DOC/name
        if options.refresh:
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(text.encode('utf-8'))
        else:
            require(dest.read_bytes()==text.encode('utf-8'), name+' differs from reviewed inputs')
    print('Release metadata, static policy and file integrity checked.')
