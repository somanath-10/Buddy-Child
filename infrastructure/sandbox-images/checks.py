import sys

from calc import add

cases = ((2, 3, 5), (-2, 1, -1), (0, 0, 0), (7, -6, 1))
ok = all(add(a, b) == expected for a, b, expected in cases)
print("passed" if ok else "failed")
sys.exit(0 if ok else 1)
