from app.round_facts import inspect_side


def test_gain_from_repeat_hits_and_incomplete_api():
    side = {"name":"ours","stars":4,"attacks":2,"members":[
        {"tag":"1","attacks":[{"defenderTag":"a","stars":3}]},
        {"tag":"2","attacks":[{"defenderTag":"b","stars":1}]},{"tag":"3","name":"Alex"}]}
    enemy = {"members":[{"tag":t} for t in "abc"]}
    assert inspect_side(side,enemy,3)["maximum"] == 7
    assert inspect_side(side,enemy,3)["unused"] == ["Alex"]
    assert "maximum" not in inspect_side({**side,"stars":5},enemy,3)
    assert "unused" not in inspect_side({**side,"attacks":3},enemy,3)
