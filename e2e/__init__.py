"""The end-to-end suite: the product on a throwaway k3s, with a mocked GitLab and a mocked Claude
API (docs/DESIGN.md#the-end-to-end-suite). Nothing here ships: no production image
copies it and nothing under src/ refers to it (tests/test_e2e_guard.py)."""
