"""agent.panel_leaves_out: does a screen copy of the panel's box leave the helper's panel out? python3 -m unittest helper.agent_panel_test"""
import io
import random
import unittest

from PIL import Image

from .agent import panel_leaves_out


def png(im):
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def town(w=785, h=176, seed=1):
    """Something like the game where the panel stands: varied, mid-bright."""
    rnd = random.Random(seed)
    im = Image.new("RGB", (w, h), (110, 85, 60))
    for _ in range(300):
        x, y = rnd.randrange(w), rnd.randrange(h)
        im.paste(tuple(rnd.randrange(60, 230) for _ in range(3)), (x, y, x + rnd.randrange(4, 40), y + rnd.randrange(4, 30)))
    return im


class PanelLeavesOut(unittest.TestCase):
    def test_the_game_in_both(self):
        g = town()
        rep = panel_leaves_out(png(g), png(g))
        self.assertIs(rep["leaves_out"], True, rep)

    def test_a_little_grain_between_the_two(self):
        g = town()
        h = g.copy()
        h.paste((255, 255, 255), (0, 0, 60, 60))   # a ball moved, a light flickered: a few % of the box
        self.assertIs(panel_leaves_out(png(h), png(g))["leaves_out"], True)

    def test_the_panel_in_the_screen_copy(self):
        g = town()
        self.assertIs(panel_leaves_out(png(Image.new("RGB", g.size, (14, 20, 25))), png(g))["leaves_out"], False)

    def test_a_black_box_in_the_screen_copy(self):
        """Job 20261204-154913: a black box where the panel stood."""
        g = town()
        self.assertIs(panel_leaves_out(png(Image.new("RGB", g.size, (0, 0, 0))), png(g))["leaves_out"], False)

    def test_a_dark_game_cannot_tell(self):
        """The game there as dark as the panel: a screen copy showing the panel would look the same. Not decided."""
        dark = Image.new("RGB", (785, 176), (12, 18, 22))
        self.assertIsNone(panel_leaves_out(png(dark), png(dark))["leaves_out"])

    def test_sizes_differ(self):
        self.assertIsNone(panel_leaves_out(png(town(100, 50)), png(town(120, 50)))["leaves_out"])


if __name__ == "__main__":
    unittest.main()
