import unittest

from fastapi import HTTPException

from live import auth


class SetuShareAuthTests(unittest.TestCase):
    def test_operator_write_requires_authorized_dt_scope(self):
        community = {"role": "community_operator", "dts": ["RN-1"]}
        discom = {"role": "discom_operator", "dts": "*"}
        viewer = {"role": "viewer", "dts": "*"}

        self.assertIs(auth.require_operator_dt("RN-1", community), community)
        self.assertIs(auth.require_operator_dt("RN-2", discom), discom)
        with self.assertRaises(HTTPException) as viewer_error:
            auth.require_operator_dt("RN-1", viewer)
        self.assertEqual(viewer_error.exception.status_code, 403)
        with self.assertRaises(HTTPException) as scope_error:
            auth.require_operator_dt("RN-2", community)
        self.assertEqual(scope_error.exception.status_code, 403)

    def test_read_scope_still_allows_viewers_but_rejects_cross_dt(self):
        viewer = {"role": "viewer", "dts": "*"}
        community = {"role": "community_operator", "dts": ["RN-1"]}

        self.assertIs(auth.require_dt("RN-2", viewer), viewer)
        with self.assertRaises(HTTPException) as scope_error:
            auth.require_dt("RN-2", community)
        self.assertEqual(scope_error.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()