"""Release 2.17 engine update, peer diagnostic and multi-URL preservation tests."""
import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

MODULE = Path(__file__).resolve().parents[1] / 'xget.py'
SPEC = importlib.util.spec_from_file_location('xget_217', MODULE)
xget = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(xget)


class Engine217Tests(unittest.TestCase):
    def test_version_and_youtube_multi_invariant(self):
        self.assertEqual(xget.VERSION, '2.17.0')
        self.assertEqual(xget.YOUTUBE_ERROR_LIMIT, 5)
        src = MODULE.read_text(encoding='utf-8')
        self.assertIn('def read_youtube_urls()', src)
        self.assertIn('def youtube_download()', src)
        self.assertIn('skip_playlist_after_errors', src)
        self.assertIn('download_archive', src)
        for delay in ('sleep_interval_requests', 'max_sleep_interval'):
            self.assertNotIn(f'"{delay}":', src)

    def test_new_torrent_flags_are_documented_and_resumable(self):
        with patch.object(xget, 'load_settings', return_value={}):
            args = xget.add_torrent_options(['aria2c'], ['test.torrent'], 1,
                                            Path('downloads'), preferences=xget.TORRENT_DEFAULTS)
        self.assertIn('--bt-stop-timeout=180', args)
        self.assertIn('--bt-tracker-connect-timeout=15', args)
        self.assertIn('--bt-save-metadata=true', args)
        self.assertIn('--continue=true', args)
        self.assertIn('--check-integrity=true', args)
        self.assertNotIn('--bt-remove-unselected-file=true', args)

    def test_saved_engine_and_timeout_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / 'xget-settings.json'
            settings_path.write_text(json.dumps({'download_dir': 'preserve-me'}))
            with patch.object(xget, 'SETTINGS_FILE', settings_path), \
                 patch.object(xget, 'find_qbittorrent', return_value='/usr/bin/qbittorrent'), \
                 patch.object(xget, 'ask', side_effect=['2', '240', 'y']):
                xget.configure_torrent_engine()
                self.assertEqual(xget.torrent_engine(), 'qbittorrent')
                self.assertEqual(xget.torrent_idle_timeout(), 240)
            saved = json.loads(settings_path.read_text())
            self.assertEqual(saved['download_dir'], 'preserve-me')
            self.assertEqual(saved['torrent_engine'], 'qbittorrent')

    def test_missing_qbittorrent_cannot_switch_or_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / 'xget-settings.json'
            settings_path.write_text('{}')
            with patch.object(xget, 'SETTINGS_FILE', settings_path), \
                 patch.object(xget, 'find_qbittorrent', return_value=None), \
                 patch.object(xget, 'ask', return_value='2'), \
                 contextlib.redirect_stdout(io.StringIO()) as out:
                xget.configure_torrent_engine()
            self.assertIn('not installed', out.getvalue())
            self.assertNotIn('torrent_engine', settings_path.read_text())

    def test_timeout_zero_disables_and_invalid_reverts_to_default(self):
        for val, expected in [('0', 0), (0, 0), (-1, 180), ('3601', 180), ('oops', 180)]:
            with self.subTest(val=val), patch.object(xget, 'load_settings', return_value={'torrent_idle_timeout': val}):
                self.assertEqual(xget.torrent_idle_timeout(), expected)

    def test_aria2_version_parsing_and_failure(self):
        ok = subprocess.CompletedProcess([], 0, 'aria2 version 1.37.0\n', '')
        with patch.object(xget.subprocess, 'run', return_value=ok):
            self.assertEqual(xget.aria2_version('aria2c'), '1.37.0')
        with patch.object(xget.subprocess, 'run', side_effect=OSError('missing')):
            self.assertIsNone(xget.aria2_version('aria2c'))

    def test_existing_qbittorrent_backend_never_invokes_aria2(self):
        with patch.object(xget, 'torrent_engine', return_value='qbittorrent'), \
             patch.object(xget, 'handoff_to_qbittorrent', return_value=True) as handoff, \
             patch.object(xget, 'aria2_base') as aria, \
             patch.object(xget, 'downloads_dir', return_value=Path('/tmp/downloads')), \
             contextlib.redirect_stdout(io.StringIO()):
            xget.torrent_download('magnet:?xt=urn:btih:abc123')
        handoff.assert_called_once()
        aria.assert_not_called()

    def test_explicit_qbittorrent_v2_requires_no_second_prompt(self):
        with patch.object(xget, 'torrent_engine', return_value='qbittorrent'), \
             patch.object(xget, 'handoff_to_qbittorrent', return_value=True) as handoff, \
             patch.object(xget, 'aria2_base') as aria, \
             patch.object(xget, 'ask', side_effect=AssertionError('Unexpected prompt')), \
             contextlib.redirect_stdout(io.StringIO()):
            xget.torrent_download('magnet:?xt=urn:btmh:1220abc')
        handoff.assert_called_once()
        aria.assert_not_called()

    def test_torrent_run_does_not_claim_complete_without_file_check(self):
        fake = subprocess.CompletedProcess(['aria2c'], 0)
        with patch.object(xget.subprocess, 'run', return_value=fake), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertTrue(xget.run(['aria2c', '--bt-stop-timeout=180'], torrent_job=True))
        self.assertIn('may remain incomplete', out.getvalue())
        self.assertNotIn('[DONE]', out.getvalue())

    def test_manual_refresh_cancel_has_no_side_effects(self):
        with patch.object(xget, 'aria2_version', return_value='1.37.0'), \
             patch.object(xget, 'ask', return_value='N'), \
             patch.object(xget, 'run') as run, \
             contextlib.redirect_stdout(io.StringIO()):
            xget.refresh_torrent_engine()
        run.assert_not_called()

    def test_windows_upgrade_uses_winget_only_on_consent(self):
        with patch.object(xget.os, 'name', 'nt'), \
             patch.object(xget, 'tool_path', return_value='winget'), \
             patch.object(xget, 'aria2_version', side_effect=['1.36.0', '1.37.0']), \
             patch.object(xget, 'ask', return_value='y'), \
             patch.object(xget, 'run', return_value=True) as run, \
             contextlib.redirect_stdout(io.StringIO()):
            xget.refresh_torrent_engine()
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[:2], ['winget', 'upgrade'])
        self.assertIn('aria2.aria2', cmd)

    def test_ubuntu_upgrade_only_upgrade(self):
        with patch.object(xget.os, 'name', 'posix'), \
             patch.object(xget.shutil, 'which', side_effect=lambda n: '/usr/bin/' + n), \
             patch.object(xget, 'aria2_version', side_effect=['1.36.0', '1.37.0']), \
             patch.object(xget, 'ask', return_value='y'), \
             patch.object(xget, 'run', return_value=True) as run, \
             contextlib.redirect_stdout(io.StringIO()):
            xget.refresh_torrent_engine()
        self.assertEqual(run.call_count, 2)
        self.assertIn('--only-upgrade', run.call_args.args[0])

    def test_installers_include_engine_upgrade_and_ejs(self):
        root = MODULE.parent
        win = (root/'install_windows.ps1').read_text()
        ubuntu = (root/'install_ubuntu.sh').read_text()
        for file in (win, ubuntu):
            self.assertIn('yt-dlp-ejs', file)
            self.assertIn('aria2', file)
        self.assertIn('winget upgrade --id "aria2.aria2"', win)
        self.assertIn('apt-get install -y --only-upgrade aria2', ubuntu)

    def test_release_docs_and_number(self):
        self.assertTrue((MODULE.parent/'README.md').read_text().startswith('# xGet 2.17.0'))
        self.assertIn('2.17.0', (MODULE.parent/'xGet-DEVELOPMENT-HANDOFF.md').read_text())


if __name__ == '__main__':
    unittest.main()
