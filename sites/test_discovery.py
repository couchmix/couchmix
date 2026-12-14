"""Run after both sites build to check links between couchmix.gg and developer.couchmix.gg."""
from pathlib import Path
import re
import unittest
from urllib.parse import urlsplit

SITES = Path(__file__).resolve().parent
HOSTS = ("couchmix.gg", "developer.couchmix.gg")


class Discovery(unittest.TestCase):
    def test_cross_site_links(self):
        for host in HOSTS:
            for name in ("llms.txt", "llms-full.txt"):
                text = (SITES / host / "dist" / name).read_text()
                for link in re.findall(r"\]\((https://[^)\s]+)\)", text):
                    url = urlsplit(link)
                    if url.netloc not in HOSTS or url.netloc == host:
                        continue
                    target = SITES / url.netloc / "dist" / url.path[1:]
                    if url.path.endswith("/"):
                        target /= "index.html"
                    self.assertTrue(target.is_file(), link)
                    if url.fragment:
                        self.assertIn(f'id="{url.fragment}"', target.read_text(), link)


if __name__ == "__main__":
    unittest.main()
