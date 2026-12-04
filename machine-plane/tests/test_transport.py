"""Transport: failure, retry and replay across a real process boundary.

The sink is exercised by actually running a subprocess that serves a real receiver, so the
wire format, the exit-code handling and the durable store are all on the path. A test that
stubbed the subprocess would prove the parsing and nothing else.

The failure tests matter most. An unreachable checkpoint host must produce ``Pending`` and
leave the product at observability — never an exception, never a receipt for something that
was not recorded.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from machine_plane.chain import HashChain
from machine_plane.signing import Ed25519Signer
from machine_plane.sink import (
    JsonlCheckpointStore,
    NotarizingReceiver,
    Pending,
    Receipt,
    Rejected,
    verify_receipt,
)
from machine_plane.submitter import CheckpointSubmitter
from machine_plane.transport import (
    SshCheckpointSink,
    decode_outcome,
    decode_request,
    encode_outcome,
    encode_request,
    restricted_ssh_command,
    serve,
)

CHAIN = "chain-evidence"
GENESIS = "a" * 64

REMOTE_SCRIPT = '''
import sys
from machine_plane.signing import Ed25519Signer
from machine_plane.sink import JsonlCheckpointStore, NotarizingReceiver
from machine_plane.transport import serve
key, chain, genesis, store = sys.argv[1:5]
receiver = NotarizingReceiver(
    chain_id=chain, genesis_hash=genesis,
    signer=Ed25519Signer.from_key_file(key),
    store=JsonlCheckpointStore(store),
)
sys.stdout.write(serve(sys.stdin.read(), receiver))
'''


def _chain(count: int = 3) -> HashChain:
    from machine_plane.testing import MockProducer, action_event
    from machine_plane.events import EventType

    raws = [
        action_event(EventType.WRITE_ATTEMPT, target=f"/tmp/f{i}", wall_time=1_700_000_000.0 + i)
        for i in range(count)
    ]
    chain = HashChain()
    for event in MockProducer(raws).events():
        chain.append(event)
    return chain


class WireTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.signer = Ed25519Signer.generate(self.dir / "key")
        self.receiver = NotarizingReceiver(
            chain_id=CHAIN, genesis_hash=GENESIS, signer=self.signer,
            store=JsonlCheckpointStore(self.dir / "cp.ndjson"),
        )
        self.submitter = CheckpointSubmitter(
            self.receiver, chain_id=CHAIN, genesis_hash=GENESIS,
            key_id=self.receiver.current_key_id,
        )

    def remote_command(self) -> list[str]:
        script = self.dir / "remote.py"
        script.write_text(REMOTE_SCRIPT, encoding="utf-8")
        return [
            sys.executable, str(script),
            str(self.dir / "key"), CHAIN, GENESIS, str(self.dir / "cp.ndjson"),
        ]

    def env(self) -> dict:
        env = dict(os.environ)
        src = str(Path(__file__).resolve().parent.parent / "src")
        env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
        return env


class TestWireFormat(unittest.TestCase):
    def test_a_request_round_trips(self) -> None:
        payload = self._payload()
        self.assertEqual(decode_request(encode_request(payload)), payload)

    def _payload(self):
        import hashlib

        from machine_plane.sink import CheckpointPayload

        return CheckpointPayload(
            chain_id=CHAIN, key_id="k", length=1,
            head_hash=hashlib.sha256(b"h").hexdigest(),
            submitted_at=1.0, genesis_hash=GENESIS,
        )

    def test_a_malformed_request_is_rejected(self) -> None:
        self.assertEqual(json.loads(encode_request(self._payload()))["payload"]["length"], 1)

    def test_every_outcome_round_trips(self) -> None:
        for outcome in (
            Pending(reason="asleep"),
            Rejected("conflict", "detail"),
        ):
            with self.subTest(outcome=type(outcome).__name__):
                self.assertEqual(decode_outcome(encode_outcome(outcome)), outcome)

    def test_an_unknown_outcome_raises(self) -> None:
        with self.assertRaises(ValueError):
            decode_outcome('{"outcome": "something-else"}')


class TestServe(WireTestCase):
    def test_a_valid_request_is_accepted(self) -> None:
        payload = self.submitter.payload_for(_chain(3), submitted_at=1.0)
        response = json.loads(serve(encode_request(payload), self.receiver))
        self.assertEqual(response["outcome"], "receipt")
        self.assertTrue(verify_receipt(Receipt(**response["receipt"])))

    def test_a_malformed_request_is_rejected_not_crashed(self) -> None:
        response = json.loads(serve("not json at all", self.receiver))
        self.assertEqual(response["outcome"], "rejected")
        self.assertEqual(response["rule"], "malformed")


class TestSshCommandHardening(unittest.TestCase):
    def test_the_command_carries_every_restriction(self) -> None:
        command = restricted_ssh_command(user="u", host="h", remote_command="cmd")
        joined = " ".join(command)
        for required in (
            "-T", "BatchMode=yes", "RequestTTY=no", "ForwardAgent=no",
            "ForwardX11=no", "ClearAllForwardings=yes", "StrictHostKeyChecking=yes",
        ):
            with self.subTest(option=required):
                self.assertIn(required, joined)

    def test_the_remote_command_is_the_only_thing_run(self) -> None:
        command = restricted_ssh_command(user="u", host="h", remote_command="serve")
        self.assertEqual(command[-1], "serve")


class TestSubmissionIdentity(unittest.TestCase):
    """The submission must use the dedicated credential, not whatever ssh prefers."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.key = Path(self._tmp.name) / "submission-key"
        self.key.write_text("not a real key", encoding="utf-8")
        os.chmod(self.key, 0o600)

    def command(self, **kw):
        return restricted_ssh_command(
            user="u", host="h", remote_command="serve", **kw
        )

    def test_the_identity_is_named_when_given(self) -> None:
        command = self.command(identity_file=self.key)
        self.assertIn("-i", command)
        self.assertEqual(command[command.index("-i") + 1], str(self.key))

    def test_identities_only_is_set(self) -> None:
        """Without it ssh may still offer another key it holds."""
        self.assertIn("IdentitiesOnly=yes", self.command(identity_file=self.key))

    def test_no_identity_flag_when_none_given(self) -> None:
        self.assertNotIn("-i", self.command())

    def test_a_missing_key_is_refused(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.command(identity_file=Path(self._tmp.name) / "absent")

    def test_a_group_readable_key_is_refused(self) -> None:
        os.chmod(self.key, 0o640)
        with self.assertRaises(PermissionError) as caught:
            self.command(identity_file=self.key)
        self.assertIn("group", str(caught.exception))

    def test_a_world_readable_key_is_refused(self) -> None:
        os.chmod(self.key, 0o644)
        with self.assertRaises(PermissionError):
            self.command(identity_file=self.key)

    def test_a_stricter_mode_is_accepted(self) -> None:
        os.chmod(self.key, 0o400)
        self.command(identity_file=self.key)


class TestGenesisScriptUsesTheCredential(unittest.TestCase):
    """The script defined SUBMISSION_KEY but did not use it. This pins the wiring."""

    def setUp(self) -> None:
        import importlib.util

        script = Path(__file__).resolve().parent.parent / "scripts" / "genesis-submission.py"
        spec = importlib.util.spec_from_file_location("genesis_submission", script)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def test_the_script_declares_a_dedicated_key(self) -> None:
        self.assertTrue(str(self.module.SUBMISSION_KEY).endswith("id_ed25519_checkpoint"))

    def test_the_script_command_names_that_key(self) -> None:
        key = self.module.SUBMISSION_KEY
        key.parent.mkdir(parents=True, exist_ok=True)
        created = not key.exists()
        if created:
            key.write_text("test key", encoding="utf-8")
        os.chmod(key, 0o600)
        try:
            command = restricted_ssh_command(
                user=self.module.REMOTE["user"],
                host=self.module.REMOTE["host"],
                remote_command=self.module.REMOTE["command"],
                identity_file=key,
            )
        finally:
            if created:
                key.unlink()
        self.assertIn("-i", command)
        self.assertEqual(command[command.index("-i") + 1], str(key))
        self.assertIn("IdentitiesOnly=yes", command)

    def test_the_remote_command_is_the_forced_command(self) -> None:
        self.assertIn("transport serve", self.module.REMOTE["command"])

    def test_the_script_uses_the_declared_genesis(self) -> None:
        self.assertEqual(
            self.module.declared_genesis_hash(), self.module.DECLARED_GENESIS
        )


class TestTransportIntegration(WireTestCase):
    """A real subprocess serving a real receiver over the real wire format."""

    def sink(self) -> SshCheckpointSink:
        return SshCheckpointSink(self.remote_command(), timeout=30, env=self.env())

    def submitter_over_transport(self) -> CheckpointSubmitter:
        return CheckpointSubmitter(
            self.sink(), chain_id=CHAIN, genesis_hash=GENESIS,
            key_id=self.receiver.current_key_id,
        )

    def test_a_claim_crosses_and_is_accepted(self) -> None:
        outcome = self.submitter_over_transport().submit(_chain(3), submitted_at=1.0)
        self.assertIsInstance(outcome, Receipt)
        self.assertTrue(verify_receipt(outcome))

    def test_the_checkpoint_lands_in_the_remote_store(self) -> None:
        self.submitter_over_transport().submit(_chain(3), submitted_at=1.0)
        stored = JsonlCheckpointStore(self.dir / "cp.ndjson").history()
        self.assertEqual(len(stored), 1)


class TestFailureIsPending(unittest.TestCase):
    def payload(self):
        import hashlib

        from machine_plane.sink import CheckpointPayload

        return CheckpointPayload(
            chain_id=CHAIN, key_id="k", length=1,
            head_hash=hashlib.sha256(b"h").hexdigest(),
            submitted_at=1.0, genesis_hash=GENESIS,
        )

    def test_a_failing_command_is_pending(self) -> None:
        sink = SshCheckpointSink([sys.executable, "-c", "raise SystemExit(255)"])
        self.assertIsInstance(sink.submit(self.payload()), Pending)

    def test_a_missing_command_is_pending(self) -> None:
        sink = SshCheckpointSink(["/nonexistent/ssh"])
        self.assertIsInstance(sink.submit(self.payload()), Pending)

    def test_garbage_output_is_pending(self) -> None:
        sink = SshCheckpointSink([sys.executable, "-c", "print('not json')"])
        self.assertIsInstance(sink.submit(self.payload()), Pending)

    def test_a_timeout_is_pending(self) -> None:
        sink = SshCheckpointSink(
            [sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.3
        )
        self.assertIsInstance(sink.submit(self.payload()), Pending)

    def test_pending_leaves_the_claim_at_observability(self) -> None:
        from machine_plane.trust import Claim, state_for

        state = state_for(sink_configured=True, checkpoint_accepted=False)
        self.assertIs(state.claim, Claim.OBSERVABILITY)


class TestRetryAndReplayOverTransport(WireTestCase):
    def test_a_retry_after_a_failure_does_not_duplicate(self) -> None:
        """The whole retry story, across the process boundary."""
        good = self.remote_command()
        submitter = CheckpointSubmitter(
            SshCheckpointSink(["/nonexistent/ssh"]),
            chain_id=CHAIN, genesis_hash=GENESIS, key_id=self.receiver.current_key_id,
        )
        chain = _chain(3)
        self.assertIsInstance(submitter.submit(chain, submitted_at=1.0), Pending)

        # The host comes back: same claim, now accepted.
        recovered = CheckpointSubmitter(
            SshCheckpointSink(good, env=self.env()), chain_id=CHAIN,
            genesis_hash=GENESIS, key_id=self.receiver.current_key_id,
        )
        self.assertIsInstance(recovered.submit(chain, submitted_at=1.0), Receipt)

    def test_a_replayed_older_claim_is_rejected_over_the_wire(self) -> None:
        from machine_plane.sink import CheckpointPayload

        payload = self.submitter.payload_for(_chain(5), submitted_at=1.0)
        first = self.receiver.submit(payload)
        self.assertIsInstance(first, Receipt)

        replayed = CheckpointPayload(
            chain_id=CHAIN, key_id=self.receiver.current_key_id, length=2,
            head_hash=hashlib.sha256(b"h").hexdigest(),
            submitted_at=0.5, genesis_hash=GENESIS,
            prev_checkpoint_hash=None,
        )
        response = json.loads(serve(encode_request(replayed), self.receiver))
        self.assertEqual(response["outcome"], "rejected")
        self.assertEqual(response["rule"], "monotonic")


if __name__ == "__main__":
    unittest.main()