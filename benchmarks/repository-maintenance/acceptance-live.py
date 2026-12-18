"""Operational acceptance: reuse the frozen cases with strict symlink setup."""
import importlib.util
import os
from pathlib import Path


# Keep the original test IDs while collecting only these two classes.
_spec = importlib.util.spec_from_file_location(__name__, Path(__file__).with_name('acceptance.py'))
_frozen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_frozen)
LedgerOperations = _frozen.LedgerOperations

WINDOWS_SYMLINK_UNAVAILABLE = {50, 1314}  # ERROR_NOT_SUPPORTED, ERROR_PRIVILEGE_NOT_HELD


class SafeExport(_frozen.SafeExport):
    symlink_coverage_limit = None

    def link(self, source, target, directory=False):
        try:
            source.symlink_to(target, target_is_directory=directory)
        except OSError as error:
            if os.name != 'nt' or getattr(error, 'winerror', None) not in WINDOWS_SYMLINK_UNAVAILABLE:
                raise
            self.symlink_coverage_limit = f'symlink unavailable: {error}'
            self.skipTest(self.symlink_coverage_limit)


def confirms_symlink_skip(test, detail):
    # A matching skip string alone is not evidence of a failed symlink call.
    return type(test) is SafeExport and test.symlink_coverage_limit == detail
