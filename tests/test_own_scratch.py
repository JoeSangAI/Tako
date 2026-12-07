"""Commands that still asked for approval after 0.3.11: the owner's own machine with a quoted or redirected command,
a here-document before it, and clearing the turn's own scratch inside a longer command. What cannot be proved safe still asks."""
import json
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
_home = tempfile.mkdtemp(prefix="tako-test-")
pathlib.Path(_home, "config.json").write_text(json.dumps({"name": "Alex"}))
os.environ["TAKO_HOME"] = _home
sys.path[:0] = [str(ROOT / "Sources/brain"), str(ROOT / "server")]
import guards  # noqa: E402

OWN = ["build-box"]  # the owner's own machine, as config.json declares it


class OwnMachineAndOwnScratch(unittest.TestCase):
    """What 0.3.11 promised: working on the owner's own machine and clearing the turn's own scratch asks nobody."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.work = pathlib.Path(self.folder.name) / "work" / "2026-12-06" / "Rocky"
        (self.work / "r").mkdir(parents=True)

    def lasting(self, command):
        return guards.lasting_command(command, str(self.work), str(self.work), own_hosts=OWN)

    def test_own_machine_with_a_quoted_command_runs(self):
        for command in ('ssh -o ConnectTimeout=8 -o BatchMode=yes build-box "sqlite3 \'file:/home/alex/library.db?mode=ro\' \'select count(*) from placements\'"',
                        'ssh build-box "python3 q1.py"', 'ssh build-box "python3 -c \'print(1)\'"', "ssh build-box python3 q1.py > cgm_out.txt"):
            self.assertIsNone(self.lasting(command), command)

    def test_own_machine_after_a_here_document_runs(self):
        script = ('cat > q1.py <<\'E\'\nimport sqlite3\ncon = sqlite3.connect("file:/home/alex/library.db?mode=ro", uri=True)\n'
                  'print(con.execute("select count(*) from t").fetchall())\nE\nssh build-box python3 q1.py > cgm_out.txt')
        self.assertIsNone(self.lasting(script), script)

    def test_clearing_its_own_scratch_in_a_longer_command_runs(self):
        work = str(self.work)
        for command in (f'cd "{work}"; python3 - <<\'E\'\nfrom pptx import Presentation\nprint(Presentation("cur.pptx").slides)\nE\nrm -rf r rr',
                        f'cd "{work}"; rm -rf r; python3 -c "print(\'ok\')"',
                        f'cd "{work}"; rm -rf r; echo "done"',
                        f'cd "{work}"; rm -rf r 2>/dev/null',
                        f'cd "{work}" && rm -rf r && python3 -c "import os; print(os.getcwd())"',
                        f'cd "{work}"; rm -rf r >/dev/null 2>&1; mkdir r',
                        f'cd "{work}"; sed -i \'\' "s/a/b/" build.py; rm -rf r'):
            self.assertIsNone(self.lasting(command), command)

    def test_what_it_cannot_prove_still_asks(self):
        work = str(self.work)
        for command in ("bash <<'E'\nrm -rf ~/Desktop/old\nE",
                        'ssh build-box "python3 -" <<\'E\'\nimport os\nos.remove("/home/alex/old")\nE',
                        "cat > go.sh <<'E'\n#!/bin/zsh\nrm -rf ~/Desktop/old\nE",
                        f'cd "{work}"; rm -rf $(ls)',
                        f'cd "{work}"; rm -rf r; sudo ls',
                        "ssh other-host \"ls\"",
                        f'cd "{work}"; (cd /tmp; rm x)',
                        "rm -rf ~/Desktop/old",
                        f'cd "{work}"; rm -rf r && ssh other-host ls',
                        f'cd "{work}"; ls | xargs rm',
                        'ssh build-box "rm -rf ~/x"',
                        f'cd "{work}"; rm -rf r; find . -name \'*.png\' -delete',
                        f'cd "{work}"; rm -rf r 2>/dev/null; scp r/a.png other-host:/tmp/'):
            self.assertIsNotNone(self.lasting(command), command)

    def test_the_wrapper_keeps_the_commands_own_quotes(self):
        self.assertEqual(guards.plain_command('/bin/zsh -lc \'ssh build-box "ls"\''), 'ssh build-box "ls"')
        self.assertEqual(guards.plain_command('ssh build-box "sqlite3 \'x\' \'select 1\'"'), 'ssh build-box "sqlite3 \'x\' \'select 1\'"')
        self.assertEqual(guards.plain_command("/bin/zsh -lc 'rm -rf rr; mkdir rr'"), "rm -rf rr; mkdir rr")
        self.assertEqual(guards.plain_command("ls -la"), "ls -la")


if __name__ == "__main__":
    unittest.main()
