import hashlib
import io
import json
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from support import Client, ROOT, archive_bytes, builder, packaged_root
import zipfile

class PackageTests(unittest.TestCase):
    def test_reproducible_archive_and_executable_mode(self):
        first = archive_bytes()
        fresh, manifest = builder.package_bytes(ROOT)
        self.assertEqual(first, fresh)
        with zipfile.ZipFile(io.BytesIO(first)) as archive:
            names=archive.namelist()
            self.assertIn('computer-mcp-plugin.toml',names)
            self.assertIn('cli-tree.json',names)
            self.assertIn('bin/plugin_runtime.py',names)
            for asset in builder.README_ASSETS:
                self.assertIn(asset,names)
                self.assertEqual(archive.read(asset),(ROOT/asset).read_bytes())
            self.assertEqual({name for name in names if name.startswith('.github/')},
                             set(builder.README_ASSETS))
            packaged_manifest=tomllib.loads(archive.read('computer-mcp-plugin.toml').decode())
            self.assertIs(type(packaged_manifest['plugin_api']),int)
            self.assertEqual(packaged_manifest['plugin_api'],1)
            for entry in archive.infolist():
                if entry.filename not in builder.README_ASSETS:
                    self.assertFalse(any(p.startswith('.') for p in Path(entry.filename).parts))
                self.assertNotIn('__pycache__',Path(entry.filename).parts)
                self.assertFalse(entry.filename.endswith(('.pyc','.pyo')))
                expected=0o755 if entry.filename in (
                    "bin/claude-mcp-adapter", "bin/claude-mcp-managed") else 0o644
                self.assertEqual(stat.S_IMODE(entry.external_attr>>16),expected)
        adapter = packaged_root() / 'bin/claude-mcp-adapter'
        self.assertTrue(adapter.stat().st_mode & stat.S_IXUSR)
        result = subprocess.run([sys.executable, '-B', str(adapter), '--version'],
                                capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), manifest['version'])

    def test_managed_inventory_binds_both_entrypoints_and_the_reviewed_print_recipe(self):
        data = archive_bytes()
        manifest = tomllib.loads((packaged_root() / 'computer-mcp-plugin.toml').read_text())
        mcp = manifest['mcp'][0]
        self.assertEqual(mcp['executable'], {'path': 'bin/claude-mcp-managed'})
        declaration = mcp['vendor_execution']
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            signature = json.loads(archive.read(declaration['signature']))
            self.assertEqual(set(declaration['files']), {
                'claude-vendor-execution.json', 'bin/claude-mcp-adapter',
                'bin/claude-mcp-managed', 'bin/claude_vendor_execution.py',
                'bin/plugin_runtime.py', 'cli-tree.json',
            })
            for path, digest in declaration['files'].items():
                self.assertEqual(hashlib.sha256(archive.read(path)).hexdigest(), digest, path)
        self.assertEqual(signature['dependency'], declaration['dependency'])
        self.assertEqual(signature['tools'], {
            'claude.run': 'acquire', 'claude.run.start': 'detached_acquire',
            'claude.run.list': 'observe', 'claude.run.result': 'observe',
            'claude.run.events': 'observe', 'claude.run.cancel': 'close',
            'claude.run.release': 'observe',
        })
        self.assertEqual(signature['workload']['kind'], 'print')
        tree = json.loads((packaged_root() / 'cli-tree.json').read_text())
        self.assertEqual(signature['probe'], ['--version'])
        self.assertIn({'args': signature['probe'], 'stdout': signature['version_stdout']},
                      tree['executable_checks'])
        cases = (
            {'prompt': "--leading 'quotes' 中文\nnext"},
            {'prompt': 'all scalar options', 'permission_mode': 'plan', 'model': 'offline',
             'resume_session_id': 'existing-session', 'max_budget_usd': 2.5,
             'effort': 'high', 'append_system_prompt': '--literal'},
            {'prompt': 'new session', 'no_session_persistence': True,
             'session_id': '12345678-1234-4234-9234-123456789012'},
            {'prompt': 'continue', 'continue_previous': True},
        )
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log = home / 'native-argv.jsonl'
        client = Client(home, {'FIXTURE_ARGV_LOG': str(log)})
        self.addCleanup(client.close)
        expected = []
        for arguments in cases:
            argv = []
            for token in signature['workload']['argv']:
                kind = token['kind']
                if kind == 'literal':
                    argv.append(token['value'])
                    continue
                value = arguments.get(token['parameter'], token.get('default'))
                if kind == 'positional':
                    argv.append(value)
                elif kind == 'flag' and value:
                    argv.append(token['flag'])
                elif kind == 'option' and value is not None:
                    if token['style'] == 'separate':
                        argv.extend([token['flag'], str(value)])
                    else:
                        argv.append(token['flag'] + '=' + str(value))
            reply = client.call('claude.run', arguments)
            self.assertFalse(reply['result']['isError'], reply)
            self.assertTrue(Client.value(reply)['completed'])
            expected.extend([signature['probe'], argv])
        observed = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(observed, expected)
        self.assertIn('--include-partial-messages', observed[1])

    def test_readme_relative_links_resolve_in_archive(self):
        data = archive_bytes()
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            readme=archive.read('README.md').decode()
            links=re.findall(r'(?:href|src|srcset)="([^"]+)"|\]\(([^)]+)\)',readme)
            for html,markdown in links:
                target=(html or markdown).split('#',1)[0]
                if target and '://' not in target:
                    self.assertIn(target,archive.namelist())

    def test_bytecode_and_local_metadata_cannot_change_release_bytes(self):
        before,_=builder.package_bytes(ROOT)
        with tempfile.TemporaryDirectory() as temp:
            copy=Path(temp)/'source';copy.mkdir()
            for name in builder.INCLUDE:
                source=ROOT/name
                if source.is_dir():shutil.copytree(source,copy/name)
                else:
                    (copy/name).parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(source,copy/name)
            (copy/'.github/assets/logo/unlisted.png').write_bytes(b'not-release-content')
            cache=copy/'bin/__pycache__';cache.mkdir(exist_ok=True)
            (cache/'arbitrary.pyc').write_bytes(b'not-release-content')
            (copy/'bin/.DS_Store').write_bytes(b'not-release-content')
            self.assertEqual(before,builder.package_bytes(copy)[0])
    def test_packaged_cli_declaration_matches_the_smoke_peer(self):
        fixture = ROOT / 'tests/Fixtures'
        smoke = json.loads((fixture / 'package_smoke.json').read_text())
        call = smoke['call']
        expected = smoke['expected']['structuredContent']['result']
        self.assertEqual(call['kind'], 'cli')
        package = packaged_root()
        manifest = tomllib.loads((package / 'computer-mcp-plugin.toml').read_text())
        self.assertEqual({dep['id'] for dep in manifest['dependencies']}, {'claude-code', 'python-runtime'})
        self.assertEqual(len(manifest['cli']), 1)
        cli = manifest['cli'][0]
        self.assertEqual(cli['id'], call['component'])
        self.assertEqual(cli['executable'], {'dependency': 'claude-code'})
        tree = json.loads((package / cli['tree']['path']).read_text())
        command = next(command for command in tree['commands'] if command['id'] == call['tool'])
        self.assertTrue(command['executable'])
        self.assertEqual(command['stdout'], 'json')
        arguments = call['arguments']
        self.assertEqual({p['name'] for p in command['parameters'] if p.get('required')}, arguments.keys())
        tokens = [token for token in command['argv']
                  if token['kind'] == 'literal' or token.get('parameter') in arguments]
        self.assertEqual(tokens, [
            {'kind': 'literal', 'value': '-p'},
            {'kind': 'literal', 'value': '--output-format=json'},
            {'kind': 'option', 'parameter': 'permission_mode', 'flag': '--permission-mode', 'style': 'equals'},
            {'kind': 'literal', 'value': '--'},
            {'kind': 'positional', 'parameter': 'prompt'},
        ])
        peer = [sys.executable, str(fixture / 'host_vendor.py')]
        home = self.enterContext(tempfile.TemporaryDirectory())
        environment = {'HOME': home, 'PATH': '/usr/bin:/bin'}
        probe = subprocess.run([*peer, '--version'], cwd=home, env=environment,
                               capture_output=True, text=True, check=True, timeout=3)
        self.assertEqual(tree['executable_checks'], [{'args': ['--version'], 'stdout': probe.stdout}])
        result = subprocess.run(
            [*peer, '-p', '--output-format=json', '--permission-mode=' + arguments['permission_mode'],
                    '--', arguments['prompt']],
            cwd=home, env=environment, input='', capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, expected['exit_code'], result.stderr)
        self.assertEqual(json.loads(result.stdout), expected['data'])

if __name__=='__main__':unittest.main()
