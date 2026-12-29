"""Exercise the installer's final startup/reboot decision without real systemd."""
from pathlib import Path
import subprocess
import tempfile
import unittest


class InstallerStartupTests(unittest.TestCase):
    def run_tail(self, *, changed=False, devices=True, answer="", fail_start=False, pending=None):
        source = (Path(__file__).resolve().parents[1] / "install.sh").read_text()
        tail = source.split("# Finish startup or explicitly offer the required reboot.", 1)[1]
        with tempfile.TemporaryDirectory() as directory:
            spi = Path(directory) / "spi"
            i2c = Path(directory) / "i2c"
            if devices:
                spi.touch()
                i2c.touch()
            tail = tail.replace("/dev/spidev0.0", str(spi)).replace("/dev/i2c-1", str(i2c))
            marker = Path(directory) / "reboot-required"
            if pending is not None:
                marker.write_text(pending + "\n")
            prelude = "set -euo pipefail\nbefore=a\nafter=" + ("b" if changed else "a") + "\n"
            prelude += "boot_id=current-boot\nreboot_marker=" + str(marker) + "\n"
            prelude += "systemctl() { echo \"SYSTEMCTL: $*\"; "
            prelude += 'if [[ "$1" == start ]]; then return ' + ("1" if fail_start else "0") + "; fi; return 0; }\n"
            # No real systemctl or Pi commands are invoked.
            return subprocess.run(["bash", "-c", prelude + "\n" + tail],
                                  input=answer, text=True, capture_output=True)

    def test_no_reboot_starts_both_services_and_checks_activity(self):
        result = self.run_tail(answer="y\n")
        self.assertEqual(result.returncode, 0)
        self.assertIn("SYSTEMCTL: start metarmap.service metarmap-portal.service", result.stdout)
        self.assertIn("SYSTEMCTL: is-active --quiet metarmap.service", result.stdout)
        self.assertIn("SYSTEMCTL: is-active --quiet metarmap-portal.service", result.stdout)
        self.assertNotIn("SYSTEMCTL: reboot", result.stdout)

    def test_reboot_required_and_confirmed(self):
        for options in ({"changed": True}, {"devices": False}):
            with self.subTest(options=options):
                result = self.run_tail(answer="y\n", **options)
                self.assertEqual(result.returncode, 0)
                self.assertIn("SYSTEMCTL: reboot", result.stdout)
                self.assertNotIn("SYSTEMCTL: start", result.stdout)

    def test_reboot_deferred_or_eof(self):
        for answer in ("n\n", "\n", ""):
            with self.subTest(answer=answer):
                result = self.run_tail(changed=True, answer=answer)
                self.assertEqual(result.returncode, 0)
                self.assertIn("Reboot deferred. Run sudo reboot", result.stdout)
                self.assertNotIn("SYSTEMCTL: reboot", result.stdout)
                self.assertNotIn("SYSTEMCTL: start", result.stdout)

    def test_pending_reboot_survives_reinstall_only_until_boot_changes(self):
        result = self.run_tail(pending="current-boot", answer="n\n")
        self.assertEqual(result.returncode, 0)
        self.assertIn("A previous installation still requires a reboot", result.stdout)
        self.assertNotIn("SYSTEMCTL: start", result.stdout)
        result = self.run_tail(pending="previous-boot")
        self.assertEqual(result.returncode, 0)
        self.assertIn("SYSTEMCTL: start metarmap.service metarmap-portal.service", result.stdout)

    def test_failed_service_start_reports_diagnostics(self):
        result = self.run_tail(fail_start=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("service startup failed", result.stderr)
        self.assertNotIn("Both METARMap services are active", result.stdout)
