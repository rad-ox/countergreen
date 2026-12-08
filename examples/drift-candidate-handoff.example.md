# Example PR review comment

**`gap_witness`: catalog lookup must return the requested item's name.**

At `39a523b..d0a0287`, the existing suite passed on `head` and on a variant that always projects item 1's name (2/2 runs each). The candidate passes on `head` (2/2) and fails on the variant (2/2): looking up item 2 returns `Pencil` instead of `Notebook`.

Independent expected source: `docs/catalog.md` at `39a523b` says “A lookup returns the stored name of the item identified by the requested ID.” The fixture stores distinct names for the two IDs. This supports a missing assertion, not a defect on `head`, approval, or a DRIFT proof event.

## Optional DRIFT candidate (review only)

Include the candidate below only on explicit reviewer request when the target repository uses DRIFT. Otherwise return the standalone review unchanged. The candidate is review text only: COUNTERGREEN never installs a binding or writes under `.drift/` or `.drift-work/`.

If requested and available, a verified native pair (`countergreen.record/1` + `countergreen.receipt/1`) or a reference to the optional, proposed downstream `evidence/1` envelope may accompany the note. Neither is a DRIFT observation or proof event.

For `unresolved_policy`, omit the `[cases.<id>]` snippet and any outcome-asserting test stub. Offer only the owner question, concrete alternatives, and acceptance criteria.

Target: `.drift/contracts/catalog.toml`, using the example `catalog-lookup@1` profile with `item_id`, `stored_names`, and `name` predicates. A real handoff must use the target repository's actual profile.

```toml
[cases.item-2-name]
at = ["unit"]
when.item_id = 2
when.stored_names = { "1" = "Pencil", "2" = "Notebook" }
then.name = "Notebook"
```

Proposed contract `[bind].code` entry: `tests/test_catalog_contract.py#test_returns_item_2_name`. Candidate test stub in that file:

```python
import unittest

from catalog import Catalog


class CatalogLookupTest(unittest.TestCase):
    def test_returns_item_2_name(self):
        catalog = Catalog({1: "Pencil", 2: "Notebook"})
        self.assertEqual(catalog.lookup(2), "Notebook")
```

Local test replay for the stub, after staging it in each scratch state:

```sh
python3 -m unittest discover -s tests -p test_catalog_contract.py
```

Snapshot approval is a separate human owner action via `drift-review` and `drift approve` in [the downstream DRIFT workflow](../references/drift-handoff.md), never in COUNTERGREEN. `owner_decision: null`.
