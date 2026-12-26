import unittest
from unittest.mock import AsyncMock, patch

import posters


class PosterSectionLockingTests(unittest.IsolatedAsyncioTestCase):
    async def test_section_saves_lock_editable_poster_before_section(self) -> None:
        store = posters.PosterStore()
        for method, args in (
            (store.save_section, ("results", "text")),
            (store.save_section_alias, ("results", "Findings")),
            (store.save_section_if_unchanged, ("results", "text", "old")),
        ):
            for row in ((11,), None):
                with self.subTest(method=method.__name__, editable=row is not None):
                    connection = AsyncMock()
                    connection.execute.return_value.fetchone.return_value = row
                    with patch.object(store, "_connect", AsyncMock(return_value=connection)):
                        self.assertEqual(await method(7, 11, *args), row is not None)
                    calls = connection.execute.await_args_list
                    statement, params = calls[0].args
                    self.assertIn("FROM poster p", statement)
                    self.assertIn("poster_access(p.uid, p.pid, %s, TRUE)", statement)
                    self.assertIn("NOT EXISTS", statement)
                    self.assertIn("purchase", statement)
                    self.assertIn("FOR UPDATE", statement)
                    self.assertEqual(params, (11, 7))
                    self.assertEqual(len(calls), 3 if row else 1)
                    if row:
                        self.assertIn("INSERT INTO section", calls[1].args[0])
                        self.assertIn("UPDATE poster", calls[2].args[0])
