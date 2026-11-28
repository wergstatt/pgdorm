from typing import assert_type

import pgdorm as pg
from tests.integration.runtime.wire.schema import Account, Transfer


def verify_disambiguated_join_types() -> None:
    q_disambig = pg.select(Transfer).join(Account, via=Transfer.from_account_id)
    assert_type(q_disambig, pg.Select[Transfer])
