"""The product rows of a wide, short table are its rows, not its longer list of column headers."""

from app.agent import tables


def test_headers_are_not_mistaken_for_the_rows():
    grid = {"cols": [{"key": f"store{i}", "total": 90} for i in range(12)], "rows": [{"article": "A", "tot": 2}, {"article": "B", "tot": 2}]}
    assert tables.find_rows(grid) == grid["rows"]
    assert tables.aggregate(grid, None, None, ["tot"])["totals"] == {"tot": 4}
    assert tables.find_rows({"columns": [{"name": "a"}, {"name": "b"}]})  # headers alone are still a list to read
