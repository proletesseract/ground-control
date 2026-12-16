"""srv/instance.py — root validation and the launch guard.

The empty template repo carries the same marker triple a working
instance does, so validate_root() says yes to it. require_projects is
the second question (critique FM-M4): a server pointed at a checkout
with no domains/*/projects/* would render a convincing empty UI over
nothing, and it must refuse LOUDLY instead — server.main turns the
ValueError into a SystemExit carrying its message verbatim.
"""
import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixture  # noqa: E402  (also puts ui/ on sys.path)

from srv import instance  # noqa: E402


class RequireProjectsTest(fixture.FixtureCase):

    def test_a_populated_root_returns_its_projects(self):
        self.assertEqual(list(instance.require_projects(self.inst.root)),
                         [(fixture.DOMAIN, fixture.PROJECT, self.proj)])

    def test_a_root_with_no_projects_is_refused_legibly(self):
        # Everything the marker triple wants is still there — only the
        # projects are gone, which is exactly the empty-checkout shape.
        shutil.rmtree(str(self.inst.root / "domains"))
        (self.inst.root / "domains").mkdir()
        self.assertEqual(instance.validate_root(str(self.inst.root)),
                         self.inst.root.resolve())
        with self.assertRaises(ValueError) as cm:
            instance.require_projects(self.inst.root)
        message = str(cm.exception)
        self.assertIn("domains/*/projects/*", message)
        self.assertIn("empty template checkout", message)
        self.assertIn(str(self.inst.root), message)  # says WHICH root

    def test_a_domain_without_projects_is_still_no_projects(self):
        shutil.rmtree(str(self.inst.project_dir.parent))
        self.assertRaises(ValueError, instance.require_projects,
                          self.inst.root)


if __name__ == "__main__":
    unittest.main()
