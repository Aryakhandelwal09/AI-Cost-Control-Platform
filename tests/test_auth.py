import sqlite3

from conftest import TMP
from gateway.auth import TeamDirectory, hash_key
from test_gateway import run


def test_only_the_hash_is_stored_and_the_real_key_works():
    con = sqlite3.connect(TMP / "test.db")
    con.execute("INSERT INTO teams VALUES (?, 'hashed', 1.0, NULL)", (hash_key("secret-key"),))
    con.commit()
    con.close()

    async def go():
        d = TeamDirectory()
        return await d.lookup("secret-key"), await d.lookup("wrong"), await d.lookup(hash_key("secret-key"))
    good, wrong, stolen_hash = run(go())
    assert good.name == "hashed"
    assert wrong is None and stolen_hash is None
