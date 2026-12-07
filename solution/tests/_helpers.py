import os, shutil, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TempProject:
    """A throwaway project folder (never inside a Claude scratchpad: Claude Code won't load CLAUDE.md there)."""
    def __enter__(self):
        self.path = tempfile.mkdtemp(prefix="pdna-test-")
        return self.path

    def __exit__(self, *a):
        shutil.rmtree(self.path, ignore_errors=True)
