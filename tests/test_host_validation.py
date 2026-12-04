"""Source-driver boundaries and inert native peer; no host build or vendor calls."""
import argparse
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

from support import process_alive

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('validate_host', ROOT / 'scripts/validate_host.py')
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
peer_spec = importlib.util.spec_from_file_location('host_vendor', ROOT / 'tests/Fixtures/host_vendor.py')
peer = importlib.util.module_from_spec(peer_spec)
peer_spec.loader.exec_module(peer)


class SourceDriverTests(unittest.TestCase):
    def test_full_commit_and_absolute_inputs(self):
        self.assertEqual(driver.revision('a' * 40), 'a' * 40)
        for value in ('master', 'a' * 39, 'A' * 40, 'HEAD'):
            with self.assertRaises(argparse.ArgumentTypeError):
                driver.revision(value)
        with self.assertRaises(argparse.ArgumentTypeError):
            driver.absolute('relative')

    def test_dirty_or_mismatched_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for answers in ([str(root), 'b'*40], [str(root), 'a'*40, ' M manifest']):
                with patch.object(driver, 'git', side_effect=answers):
                    with self.assertRaises(ValueError):
                        driver.verify_source(root, 'a'*40)
            with patch.object(driver, 'git', side_effect=[str(root), 'a'*40, '']):
                driver.verify_source(root, 'a'*40)

    def test_output_and_inputs_cannot_overlap(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for host, plugin, output in [(root/'h', root/'h/p', root/'o'),
                                          (root/'h', root/'p', root/'p/o'),
                                          (root/'h', root/'p', root)]:
                with self.assertRaises(ValueError):
                    driver.validate_locations(host, plugin, output)
            driver.validate_locations(root/'h', root/'p', root/'o')

    def test_output_overlap_uses_case_insensitive_filesystem_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            sources = root/'Sources'
            host = sources/'Host'
            plugin = sources/'Plugin'
            host.mkdir(parents=True)
            plugin.mkdir()
            alias = root/'sources'
            if not alias.is_dir():
                self.skipTest('Temporary filesystem is case-sensitive')

            driver.validate_locations(host, plugin, driver.absolute(str(alias/'evidence')))
            for output in (alias/'host'/'new'/'evidence', alias/'plugin'/'evidence', alias):
                with self.subTest(output=output):
                    with self.assertRaisesRegex(ValueError, 'Output must be outside'):
                        driver.validate_locations(host, plugin, driver.absolute(str(output)))
            with self.assertRaisesRegex(ValueError, 'separate, non-nested'):
                driver.validate_locations(host, alias/'host', root/'evidence')

    def test_output_accepts_a_fresh_external_path_and_refuses_an_existing_one(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            host, plugin = root/'Host', root/'Plugin'
            host.mkdir()
            plugin.mkdir()
            output = root/'runs'/'evidence'
            driver.validate_locations(host, plugin, output)
            self.assertFalse(output.parent.exists())
            output.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'new external directory'):
                driver.validate_locations(host, plugin, output)

    def test_export_refuses_links_traversal_and_preserves_modes(self):
        for name, kind in [('../escape', tarfile.REGTYPE), ('link', tarfile.SYMTYPE),
                           ('regular', tarfile.REGTYPE)]:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                archive = Path(temp)/'source.tar'
                with tarfile.open(archive, 'w') as stream:
                    item = tarfile.TarInfo(name); item.type = kind; item.mode = 0o755
                    item.size = 1 if kind == tarfile.REGTYPE else 0
                    stream.addfile(item, io.BytesIO(b'x') if item.size else None)
                target = Path(temp)/'snapshot'
                if name == 'regular':
                    driver.extract_source(archive, target)
                    self.assertEqual((target/name).read_bytes(), b'x')
                    self.assertEqual((target/name).stat().st_mode & 0o777, 0o755)
                else:
                    with self.assertRaises(ValueError):
                        driver.extract_source(archive, target)

    def test_evidence_requires_one_fresh_test_and_exact_cases(self):
        valid = {'kind':'deterministic','run_id':'fresh','tests_executed':1,
                 'cases':sorted(driver.REGISTERED_CASES)}
        driver.validate_evidence(valid, 'fresh', driver.REGISTERED_CASES)
        for changes in ({'tests_executed':0}, {'tests_executed':2}, {'tests_executed':True},
                        {'run_id':'stale'}, {'cases':[]}, {'cases':valid['cases']*2}):
            with self.assertRaises(ValueError):
                driver.validate_evidence(dict(valid, **changes), 'fresh', driver.REGISTERED_CASES)

    def test_selectors_cover_exactly_their_independent_tests(self):
        fixture = (ROOT / driver.INPUTS[2]).read_text()
        methods = re.findall(r'@Test func (\w+)\(', fixture)
        source_methods = [method for method in methods if method.startswith('source')]
        registered_method = 'registeredManagedPrint'
        self.assertCountEqual(methods, source_methods + [registered_method])
        for suite, expected in {
            'source': source_methods, 'registered-print': [registered_method], 'all': methods,
        }.items():
            selector = re.compile(driver.SELECTORS[suite])
            for suffix in ('', '/Tests/ClaudeSourceIntegrationTests.swift:10:3'):
                actual = [method for method in methods if selector.search(
                    f'ComputerMCPMacOSTests.ClaudeSourceIntegrationTests/{method}(){suffix}')]
                self.assertCountEqual(actual, expected)
            self.assertNotRegex(
                'ComputerMCPMacOSTests.ClaudeSourceIntegrationTests/registeredManagedPrintOther()',
                selector)

    def test_combined_evidence_requires_fresh_fragments_from_both_suites(self):
        source = driver.SOURCE_CASES
        registered = driver.REGISTERED_CASES
        tests = {**source, 'registeredManagedPrint': registered}

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'cases.json'
            report = {'kind': 'deterministic', 'run_id': 'fresh', 'tests_executed': 1}
            for method, cases in tests.items():
                output.with_name(f'cases-{method}.json').write_text(
                    json.dumps(dict(report, cases=sorted(cases))))
            for name in ('sourceHostRemoval', 'registeredManagedPrint'):
                fragment = output.with_name(f'cases-{name}.json')
                original = fragment.read_text()
                fragment.unlink()
                with self.assertRaises(ValueError):
                    driver.collect_evidence(output, 'fresh', 'all')
                fragment.write_text(json.dumps(dict(json.loads(original), run_id='stale')))
                with self.assertRaises(ValueError):
                    driver.collect_evidence(output, 'fresh', 'all')
                fragment.write_text(original)
            for suite in ('source', 'registered-print'):
                with self.assertRaises(ValueError):
                    driver.collect_evidence(output, 'fresh', suite)
            self.assertFalse(output.exists())
            combined = driver.collect_evidence(output, 'fresh', 'all')
            self.assertEqual(combined, json.loads(output.read_text()))
            self.assertEqual(combined['tests_executed'], len(tests))
            self.assertCountEqual(combined['cases'], set().union(*tests.values()))

    def test_process_exit_timeout_and_log_bound(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            driver.run_process([sys.executable, '-c', 'print(1)'], root, dict(os.environ), root/'ok', 2)
            self.assertEqual((root/'ok').read_text().strip(), '1')
            with self.assertRaisesRegex(RuntimeError, 'Command exited 3'):
                driver.run_process([sys.executable, '-c', 'raise SystemExit(3)'], root, dict(os.environ), root/'failure', 2)
            with self.assertRaisesRegex(TimeoutError, 'exceeded its deadline'):
                driver.run_process([sys.executable, '-c', 'import time;time.sleep(30)'], root, dict(os.environ), root/'timeout', .1)
            with self.assertRaisesRegex(RuntimeError, '32 MiB output bound'):
                driver.run_process([sys.executable, '-c', 'import sys;sys.stdout.write("x"*(33*1024*1024))'], root, dict(os.environ), root/'overflow', 3)

    def test_exit_during_group_signal_preserves_overflow_and_reaps(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            command = [sys.executable, '-c', '\n'.join((
                'from pathlib import Path',
                'import sys, time',
                'sys.stdout.write("x"*(33*1024*1024))',
                'sys.stdout.flush()',
                'while not Path("release").exists(): time.sleep(.01)',
            ))]

            def exit_before_signal(pgid, sig):
                self.assertEqual(sig, signal.SIGKILL)
                (root/'release').touch()
                deadline = time.monotonic() + 2
                flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
                while os.waitid(os.P_PID, pgid, flags) is None:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.01)
                raise PermissionError(errno.EPERM, 'group has only a zombie')

            with patch.object(driver.os, 'killpg', side_effect=exit_before_signal) as killpg:
                with self.assertRaisesRegex(RuntimeError, '^Command exceeded its 32 MiB output bound$'):
                    driver.run_process(command, root, dict(os.environ), root/'overflow', 3)
            self.assertEqual(killpg.call_count, 1)
            with self.assertRaises(ChildProcessError):
                os.waitpid(killpg.call_args.args[0], os.WNOHANG)

    def test_denied_group_signal_reports_live_members_and_reaps_leader(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            command = [sys.executable, '-c', 'import time; time.sleep(30)']
            denied = PermissionError(errno.EPERM, 'signal denied')
            with patch.object(driver.os, 'killpg', side_effect=denied) as killpg:
                with self.assertRaisesRegex(RuntimeError, 'exceeded its deadline.*cleanup failed') as failure:
                    driver.run_process(command, root, dict(os.environ), root/'timeout', .1)
            self.assertIs(failure.exception.__cause__, denied)
            self.assertEqual(killpg.call_count, 1)
            with self.assertRaises(ChildProcessError):
                os.waitpid(killpg.call_args.args[0], os.WNOHANG)

    def test_exited_leader_pins_group_until_descendant_is_terminated(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            command = [sys.executable, '-c', '\n'.join((
                'import subprocess, sys',
                'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])',
                'print(child.pid)',
            ))]
            signal_group = os.killpg

            def signal_before_reaping(pgid, sig):
                status = os.waitid(os.P_PID, pgid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                self.assertEqual(status.si_pid, pgid)
                signal_group(pgid, sig)

            with patch.object(driver.os, 'killpg', side_effect=signal_before_reaping):
                with self.assertRaisesRegex(RuntimeError, 'left live descendants'):
                    driver.run_process(command, root, dict(os.environ), root/'descendant', 3)
            self.assertFalse(process_alive(int((root/'descendant').read_text())))

    def test_cli_help_and_missing_inputs(self):
        command = [sys.executable, str(ROOT/'scripts/validate_host.py')]
        self.assertEqual(subprocess.run(command+['--help'], capture_output=True, timeout=3).returncode, 0)
        self.assertEqual(subprocess.run(command, capture_output=True, timeout=3).returncode, 2)

    def test_failed_run_cleans_staged_snapshots_and_records_exact_pair(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            host=root/'host'; plugin=root/'plugin'; host.mkdir(); plugin.mkdir()
            for name in driver.INPUTS:
                path=plugin/name; path.parent.mkdir(parents=True,exist_ok=True); path.write_text('input')
            args=argparse.Namespace(host_source=host, plugin_source=plugin, host_sha='a'*40,
                                    plugin_sha='b'*40, output=root/'run', timeout=1, suite='source')
            def export(source, sha, destination, environment, output):
                destination.mkdir()
                if destination.name=='host-source':
                    sources = destination/'Tests'/driver.HOST_TEST_TARGET
                    sources.mkdir(parents=True)
                    (destination/'Package.swift').write_text('Host manifest')
                else:
                    for name in driver.INPUTS:
                        path=destination/name; path.parent.mkdir(parents=True,exist_ok=True)
                        path.write_bytes((plugin/name).read_bytes())

            def fail_swift(command, cwd, environment, log, timeout):
                self.assertEqual((cwd/'Package.swift').read_text(), 'Host manifest')
                self.assertEqual((cwd/'Tests'/driver.HOST_TEST_TARGET/driver.FIXTURE).read_text(), 'input')
                self.assertEqual(command[command.index('--test-product') + 1], driver.HOST_TEST_TARGET)
                raise RuntimeError('test failure')

            with patch.object(driver,'verify_source'), patch.object(driver,'export_source',side_effect=export), patch.object(driver,'run_process',side_effect=fail_swift):
                with self.assertRaisesRegex(RuntimeError, 'test failure'): driver.run(args)
            receipt=json.loads((args.output/'receipt.json').read_text())
            self.assertEqual((receipt['host_sha'],receipt['plugin_sha']),('a'*40,'b'*40))
            self.assertEqual(receipt['status'],'failed')
            self.assertFalse((args.output/'host-source').exists())
            self.assertFalse((args.output/'plugin-source').exists())

    def test_native_peer_preserves_explicit_mode_session_and_argv(self):
        with tempfile.TemporaryDirectory() as temp:
            arguments=['--permission-mode','plan','--output-format','stream-json',
                       '--resume=saved-session','--',"--leading 'quote' 中文\ntext"]
            result=subprocess.run([sys.executable,str(ROOT/'tests/Fixtures/host_vendor.py'),*arguments],cwd=temp,input="",capture_output=True,text=True,timeout=3)
            self.assertEqual(result.returncode,0,result.stderr)
            frame=json.loads(result.stdout.splitlines()[-1])
            self.assertEqual(frame['session_id'],'saved-session')
            self.assertEqual(frame['observed_permission_mode'],'plan')
            self.assertEqual(json.loads((Path(temp)/'native-calls.jsonl').read_text())['argv'],arguments)


if __name__ == '__main__':
    unittest.main()
