from relay.store import action_fingerprint

def test_fingerprint_stable_and_action_specific():
    a = {'type':'refund','params':{'resource_id':'order-1','amount_minor':2500,'currency':'INR'}}
    b = {'type':'refund','params':{'resource_id':'order-1','amount_minor':2500,'currency':'INR'}}
    c = {'type':'refund','params':{'resource_id':'order-1','amount_minor':2501,'currency':'INR'}}
    assert action_fingerprint(a) == action_fingerprint(b)
    assert action_fingerprint(a) != action_fingerprint(c)

def test_fingerprint_distinguishes_resource_and_action():
    a = {'type':'refund','params':{'resource_id':'order-1'}}
    b = {'type':'cancel','params':{'resource_id':'order-1'}}
    assert action_fingerprint(a) != action_fingerprint(b)
