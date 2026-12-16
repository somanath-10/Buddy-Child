import unittest
from intervals import merge_intervals


class IntervalTests(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(merge_intervals([]), [])

    def test_nested(self):
        self.assertEqual(merge_intervals([[1, 10], [2, 3], [4, 6]]), [[1, 10]])

    def test_touching(self):
        self.assertEqual(merge_intervals([[1, 2], [2, 3]]), [[1, 3]])

    def test_unsorted(self):
        self.assertEqual(merge_intervals([[8, 10], [1, 3], [2, 6]]), [[1, 6], [8, 10]])

    def test_input_unchanged(self):
        original = [[5, 7], [1, 3]]
        merge_intervals(original)
        self.assertEqual(original, [[5, 7], [1, 3]])

    def test_invalid_reversed(self):
        with self.assertRaises(ValueError):
            merge_intervals([[4, 1]])


if __name__ == "__main__":
    unittest.main()
