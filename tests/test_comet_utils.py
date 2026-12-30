import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app, db
from app.commons.comet_utils import (
    find_comet_by_cobs_name,
    load_all_mpc_comets,
    update_comets_cobs_observations,
    update_comets_positions,
)
from app.models import Comet, CometObservation

MPC_MALFORMED_RECORD = b'              **** 01  1       0.00      0.00        0         0         0                  9.0  4.0\n'
MPC_COMET_RECORD = (
    b'    CJ42E00A  2028 09 13.9899  1.277087  0.934833  335.5774  172.3196   37.8720  20261230  13.5  4.0'
    b'  C/1942 EA (Vaisala)                                      MPEC 2026-K60\n'
)


class CometUtilsTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app('testing')
        self.app_context = self.app.app_context()
        self.app_context.push()
        db.create_all()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.app_context.pop()

    def _add_comet(self, designation, comet_id=None, eval_mag=12.0):
        comet = Comet(
            comet_id=comet_id or designation.replace('/', '').replace(' ', ''),
            designation=designation,
            eval_mag=eval_mag,
            mag=eval_mag,
        )
        db.session.add(comet)
        db.session.commit()
        return comet

    def test_find_comet_by_cobs_name_matches_legacy_numbered_suffix(self):
        comet = self._add_comet('10P/Tempel')

        found = find_comet_by_cobs_name('10P/Tempel 2')

        self.assertEqual(found.id, comet.id)

    def test_find_comet_by_cobs_name_preserves_existing_prefix_match(self):
        comet = self._add_comet('C/2025 X1 (Example)')

        found = find_comet_by_cobs_name('C/2025 X1')

        self.assertEqual(found.id, comet.id)

    def test_find_comet_by_cobs_name_returns_none_for_unmatched_name(self):
        self._add_comet('10P/Tempel')

        found = find_comet_by_cobs_name('99P/Unknown')

        self.assertIsNone(found)

    def test_update_comets_cobs_observations_imports_legacy_numbered_suffix(self):
        comet = self._add_comet('10P/Tempel', comet_id='0010P', eval_mag=14.0)
        html = b'''
            <html>
              <body>
                <p class="text-info">
                  <strong><a>10P/Tempel 2</a></strong>
                  <strong>2026</strong>
                  <code>Jul 2.5, 9.8, 3' (Observer; note)</code>
                </p>
              </body>
            </html>
        '''

        with patch('app.commons.comet_utils.requests.get', return_value=SimpleNamespace(content=html)):
            update_comets_cobs_observations()

        observations = CometObservation.query.filter_by(comet_id=comet.id).all()
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0].mag, 9.8)
        self.assertEqual(observations[0].coma_diameter, 3.0)

    def test_update_comets_cobs_observations_skips_shibaev_observations(self):
        comet = self._add_comet('10P/Tempel', comet_id='0010P', eval_mag=14.0)
        html = b'''
            <html>
              <body>
                <p class="text-info">
                  <strong><a>10P/Tempel</a></strong>
                  <strong>2026</strong>
                  <code>Jul 2.5, 9.8, 3' (A. Shibaev; false observation)<br/>Jul 3.5, 10.1, 2' (Observer; note)</code>
                </p>
              </body>
            </html>
        '''

        with patch('app.commons.comet_utils.requests.get', return_value=SimpleNamespace(content=html)):
            update_comets_cobs_observations()

        observations = CometObservation.query.filter_by(comet_id=comet.id).all()
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0].mag, 10.1)

    def test_malformed_mpc_record_does_not_break_positions(self):
        comet = self._add_comet('C/1942 EA (Vaisala)', comet_id='J42E00A')

        with patch('app.commons.comet_utils.load.open', return_value=BytesIO(MPC_MALFORMED_RECORD + MPC_COMET_RECORD)):
            all_mpc_comets = load_all_mpc_comets(True)
        update_comets_positions(all_mpc_comets)

        self.assertEqual(list(all_mpc_comets['comet_id']), ['J42E00A'])
        db.session.expire_all()
        self.assertIsNotNone(db.session.get(Comet, comet.id).cur_ra)


if __name__ == '__main__':
    unittest.main()
