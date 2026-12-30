import unittest

from fchart3.deepsky_catalog import DeepskyCatalog
from fchart3.deepsky_object import DeepskyObject, DsoType


def _dso(cat, name, dso_type, mag):
    dso = DeepskyObject()
    dso.cat = cat
    dso.name = name
    dso.type = dso_type
    dso.mag = mag
    dso.ra = 0.25
    dso.dec = 1.06
    dso.visible = True
    return dso


class DeepskyUnknownMagTestCase(unittest.TestCase):

    def _selected(self, dso, maglim):
        return DeepskyCatalog([dso]).select_deepsky((0.25, 1.06), 0.02, maglim) == [dso]

    def test_nebula_and_open_cluster_without_mag_use_substitute_limit(self):
        for dso in (_dso('IC', '63', DsoType.N, 100.0), _dso('Ru', '1', DsoType.OC, 100.0)):
            with self.subTest(cat=dso.cat):
                self.assertFalse(self._selected(dso, 14.9))
                self.assertTrue(self._selected(dso, 15.0))
                self.assertEqual(100.0, dso.mag)

    def test_known_mag_is_respected(self):
        dso = _dso('NGC', '1', DsoType.N, 16.0)
        self.assertFalse(self._selected(dso, 15.9))
        self.assertTrue(self._selected(dso, 16.0))

    def test_other_objects_without_mag_stay_hidden(self):
        for dso in (_dso('PGC', '1', DsoType.G, 100.0),
                    _dso('B', '1', DsoType.N, 79.9),
                    _dso('B', '2', DsoType.N, 100.0),
                    _dso('LDN', '1', DsoType.N, 100.0)):
            with self.subTest(cat=dso.cat, mag=dso.mag):
                self.assertFalse(self._selected(dso, 18.0))


if __name__ == '__main__':
    unittest.main()
