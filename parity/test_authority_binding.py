import importlib.util
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location('ledger_authority', Path(__file__).with_name('write-ledger.py'))
ledger = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ledger)


class AuthorityBindingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'scripts').mkdir()
        (self.root / 'scripts/test').write_text('NM_REFERENCE_SHA_PINNED="' + 'a' * 40 + '"\n')

    def bind(self, observed, requested=None, dirty=''):
        env = {'NM_REFERENCE_ROOT': str(self.root / 'reference')}
        if requested is not None:
            env['NM_REFERENCE_SHA'] = requested
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(ledger.subprocess, 'check_output', side_effect=[observed + '\n', dirty]), \
                mock.patch.object(ledger.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'c' * 40 + '\n', '')):
            return ledger.ledger_binding(self.root)

    def test_observed_current_authority_is_recorded(self):
        self.assertEqual(self.bind('a' * 40), {'source': 'c' * 40, 'pin': 'a' * 40, 'authority': {'kind': 'clean-git', 'commit': 'a' * 40}})

    def test_verified_override_is_truthfully_recorded(self):
        self.assertEqual(self.bind('b' * 40, 'b' * 40)['pin'], 'b' * 40)

    def test_wrong_observed_authority_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'authority'):
            self.bind('b' * 40)

    def test_dirty_authority_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'clean'):
            self.bind('a' * 40, dirty=' M shader.glsl\n')

    def test_malformed_override_is_rejected(self):
        with self.assertRaises(ValueError):
            self.bind('a' * 40, requested='main')

    def test_missing_reference_cannot_create_binding(self):
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            ledger.ledger_binding(self.root)

    def test_hero_protocol_preserves_historical_and_current_contracts(self):
        old = ledger.PRESENT_HERO_PROTOCOL
        current = '06070900e506b6c8ff6eb7b12d33e6c1bf285108'
        with mock.patch.dict(os.environ, {'NM_REFERENCE_SHA': old['reference_sha']}, clear=True):
            self.assertEqual(ledger.hero_protocol(self.root), old)
        with mock.patch.dict(os.environ, {'NM_REFERENCE_SHA': current}, clear=True):
            self.assertEqual(ledger.hero_protocol(self.root), dict(old, reference_sha=current))

    def test_hero_protocol_follows_a_pin_move(self):
        old = ledger.PRESENT_HERO_PROTOCOL
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ledger.hero_protocol(self.root), dict(old, reference_sha='a' * 40))
            (self.root / 'scripts/test').write_text('NM_REFERENCE_SHA_PINNED="' + 'd' * 40 + '"\n')
            self.assertEqual(ledger.hero_protocol(self.root), dict(old, reference_sha='d' * 40))

    def test_hero_protocol_rejects_a_malformed_authority(self):
        with mock.patch.dict(os.environ, {'NM_REFERENCE_SHA': 'main'}, clear=True):
            with self.assertRaisesRegex(ValueError, 'full commit SHA'):
                ledger.hero_protocol(self.root)
        (self.root / 'scripts/test').write_text('no pin here\n')
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'full commit SHA'):
                ledger.hero_protocol(self.root)


class AuthorityPinParsingTests(unittest.TestCase):
    """requested_authority(): which pin text is accepted, and what a bad one reports."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'scripts').mkdir()

    def pin(self, text, environ=None):
        (self.root / 'scripts/test').write_text(text)
        with mock.patch.dict(os.environ, environ or {}, clear=True):
            return ledger.requested_authority(self.root)

    def test_pin_accepts_one_leading_and_one_trailing_character(self):
        # A CRLF checkout and a trailing blank line must not defeat the pin.
        for text in ('NM_REFERENCE_SHA_PINNED="%s"\r\n' % ('a' * 40),
                     'NM_REFERENCE_SHA_PINNED="%s"\n\n' % ('a' * 40)):
            self.assertEqual(self.pin(text), 'a' * 40, repr(text))

    def test_pin_must_match_a_whole_line_at_anchor(self):
        for text in ('export NM_REFERENCE_SHA_PINNED="%s"\n' % ('a' * 40),
                     'NM_REFERENCE_SHA_PINNED="%s" \n' % ('a' * 40),
                     "NM_REFERENCE_SHA_PINNED='%s'\n" % ('a' * 40),
                     '# NM_REFERENCE_SHA_PINNED="%s"\n' % ('a' * 40)):
            with self.assertRaisesRegex(ValueError, 'full commit SHA'):
                self.pin(text)

    def test_pin_rejects_length_and_case_variants(self):
        for sha in ('a' * 39, 'a' * 41, 'A' * 40, 'g' * 40):
            with self.assertRaisesRegex(ValueError, 'full commit SHA'):
                self.pin('NM_REFERENCE_SHA_PINNED="%s"\n' % sha)

    def test_environment_override_wins_over_a_valid_pin_and_is_validated(self):
        text = 'NM_REFERENCE_SHA_PINNED="%s"\n' % ('a' * 40)
        self.assertEqual(self.pin(text, {'NM_REFERENCE_SHA': 'b' * 40}), 'b' * 40)
        for override in ('', ' ', ' ' + 'b' * 40, 'b' * 40 + '\n', 'B' * 40):
            with self.assertRaisesRegex(ValueError, 'full commit SHA'):
                self.pin(text, {'NM_REFERENCE_SHA': override})

    def test_unreadable_pin_file_names_the_pin_not_the_sha(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'requested authority pin'):
                ledger.requested_authority(self.root)
            (self.root / 'scripts/test').write_text('x')
            (self.root / 'scripts/test').chmod(0o000)
            self.addCleanup((self.root / 'scripts/test').chmod, 0o600)
            if os.access(self.root / 'scripts/test', os.R_OK):
                self.skipTest('permissions are not enforced for this user')
            with self.assertRaisesRegex(ValueError, 'requested authority pin'):
                ledger.requested_authority(self.root)

    def test_missing_pin_file_is_reported_even_when_an_override_is_set(self):
        # The pin file is read before the override is consulted, so a vanished pin
        # stays a readable-pin failure rather than silently trusting the override.
        with mock.patch.dict(os.environ, {'NM_REFERENCE_SHA': 'b' * 40}, clear=True):
            with self.assertRaisesRegex(ValueError, 'requested authority pin'):
                ledger.requested_authority(self.root)

    def test_undecodable_pin_file_names_the_pin_not_a_codec_error(self):
        # The pin is decoded before it is matched; a binary/latin-1 pin file must
        # still report the pin as unreadable rather than a raw decode traceback.
        (self.root / 'scripts/test').write_bytes(b'NM_REFERENCE_SHA_PINNED="\xff\xfe"\n')
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'requested authority pin'):
                ledger.requested_authority(self.root)

    def test_two_pins_are_refused_rather_than_resolved_first_or_last(self):
        # scripts/test is bash: sourcing it keeps the *last* assignment, while this
        # reader used to keep the *first* match — a two-pin file would bind the
        # ledger to an authority the gates never used. Neither end is authoritative,
        # so the ambiguity is refused instead of silently resolved.
        first, second = 'a' * 40, 'e' * 40
        text = ('NM_REFERENCE_SHA_PINNED="%s"\nNM_REFERENCE_SHA_PINNED="%s"\n' % (first, second))
        with self.assertRaisesRegex(ValueError, 'exactly one commit SHA'):
            self.pin(text)

    def test_a_malformed_pin_line_beside_a_valid_one_is_not_an_ambiguity(self):
        # A non-SHA NM_REFERENCE_SHA_PINNED= line is not a pin at all: it cannot be
        # the authority bash resolves either, so it must not be counted as a second
        # one and turn a readable pin file into a hard failure.
        self.assertEqual(
            self.pin('NM_REFERENCE_SHA_PINNED="stale"\nNM_REFERENCE_SHA_PINNED="%s"\n' % ('b' * 40)),
            'b' * 40)

    def test_directory_in_place_of_the_pin_file_is_reported_as_unreadable(self):
        (self.root / 'scripts/test').mkdir()
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'requested authority pin'):
                ledger.requested_authority(self.root)


class LedgerBindingEdgeTests(unittest.TestCase):
    """ledger_binding(): the ledger bytes it binds, and the failures it must report."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'scripts').mkdir()
        (self.root / 'scripts/test').write_text('NM_REFERENCE_SHA_PINNED="' + 'a' * 40 + '"\n')

    def binding(self, ledger_path, head=None):
        run = head if head is not None else subprocess.CompletedProcess([], 0, 'c' * 40 + '\n', '')
        with mock.patch.dict(os.environ, {'NM_REFERENCE_ROOT': str(self.root / 'reference')}, clear=True), \
                mock.patch.object(ledger.subprocess, 'check_output', side_effect=['a' * 40 + '\n', '']), \
                mock.patch.object(ledger.subprocess, 'run', return_value=run):
            return ledger.ledger_binding(self.root, ledger_path)

    def test_binding_records_the_exact_ledger_bytes(self):
        target = self.root / 'ledger.tsv'
        target.write_bytes(b'case\tverdict\n')
        first = self.binding(target)['ledger_sha256']
        self.assertEqual(first, hashlib.sha256(b'case\tverdict\n').hexdigest())
        target.write_bytes(b'case\tverdict\r\n')
        self.assertNotEqual(self.binding(target)['ledger_sha256'], first)

    def test_binding_omits_the_ledger_sha_when_no_ledger_is_given(self):
        self.assertNotIn('ledger_sha256', self.binding(None))

    def test_empty_ledger_still_binds_its_own_bytes(self):
        target = self.root / 'ledger.tsv'
        target.write_bytes(b'')
        self.assertEqual(self.binding(target)['ledger_sha256'],
                         hashlib.sha256(b'').hexdigest())

    def test_missing_ledger_reports_the_binding_failure_it_cannot_satisfy(self):
        # The binding cannot be written when the bytes it must hash are gone; the
        # failure has to be the documented ValueError, not a bare OSError that
        # would escape main()'s except clause and kill the run after the ledger
        # was already replaced.
        with self.assertRaises(ValueError):
            self.binding(self.root / 'absent.tsv')

    def test_unreadable_head_is_reported_as_a_binding_failure(self):
        with self.assertRaisesRegex(ValueError, 'cannot bind the ledger: .*fatal: not a git repository'):
            self.binding(None, head=subprocess.CompletedProcess([], 128, '', 'fatal: not a git repository\n'))
        # An empty stderr must not degrade into the message-less "cannot bind the ledger: ".
        with self.assertRaisesRegex(ValueError, r'cannot bind the ledger: git rev-parse exited 1$'):
            self.binding(None, head=subprocess.CompletedProcess([], 1, '', ''))
        with self.assertRaisesRegex(ValueError, 'git rev-parse exited 2'):
            self.binding(None, head=subprocess.CompletedProcess([], 2, '', ' \n\t\n'))

    def test_verbose_head_stderr_is_truncated_to_two_hundred_characters(self):
        stderr = 'fatal: ' + 'x' * 400 + '\n'
        with self.assertRaises(ValueError) as caught:
            self.binding(None, head=subprocess.CompletedProcess([], 128, '', stderr))
        message = str(caught.exception)
        self.assertEqual(message, 'cannot bind the ledger: ' + stderr.strip()[:200])
        self.assertEqual(len(message), len('cannot bind the ledger: ') + 200)

    def test_ledger_path_that_is_a_directory_is_reported_as_a_binding_failure(self):
        target = self.root / 'ledger.tsv'
        target.mkdir()
        with self.assertRaisesRegex(ValueError, 'cannot bind the ledger: .*ledger.tsv'):
            self.binding(target)


class HeroProtocolIsolationTests(unittest.TestCase):
    """hero_protocol() must hand each caller a private copy of the canonical contract."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'scripts').mkdir()
        (self.root / 'scripts/test').write_text('NM_REFERENCE_SHA_PINNED="' + 'a' * 40 + '"\n')

    def test_mutating_a_returned_protocol_does_not_reach_the_canonical_constant(self):
        canonical = {name: list(value) if isinstance(value, list) else value
                     for name, value in ledger.PRESENT_HERO_PROTOCOL.items()}
        self.addCleanup(lambda: ledger.PRESENT_HERO_PROTOCOL.update(canonical))
        with mock.patch.dict(os.environ, {}, clear=True):
            first = ledger.hero_protocol(self.root)
            first['native_samples'].append(7)
            first['reference_frames'][:] = [1]
            self.assertEqual(ledger.PRESENT_HERO_PROTOCOL['native_samples'], [1, 2, 8])
            self.assertEqual(ledger.PRESENT_HERO_PROTOCOL['reference_frames'], [1, 2, 8])
            second = ledger.hero_protocol(self.root)
        self.assertEqual(second['native_samples'], [1, 2, 8])
        self.assertEqual(second['reference_frames'], [1, 2, 8])
        self.assertIsNot(second['native_samples'], ledger.PRESENT_HERO_PROTOCOL['native_samples'])

    def test_protocol_scalar_contract_is_unchanged(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            protocol = ledger.hero_protocol(self.root)
        self.assertEqual((protocol['size'], protocol['time'], protocol['timestep']), (256, 0.25, 0))
        self.assertEqual(protocol['initial_state'], 'zeroed')
        self.assertEqual(protocol['native_frames'], 8)
        self.assertEqual(protocol['reference_sha'], 'a' * 40)
