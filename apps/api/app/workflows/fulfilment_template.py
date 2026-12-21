"""Example built entirely from the editor's API and Code steps."""

ANALYSIS = """
def rows(step, key):
    data = steps[step]
    if len(data[key]) != data["total"] or len(set(x["id"] for x in data[key])) != data["total"]:
        raise ValueError("Incomplete or duplicate " + key)
    return data[key]
carts = rows("s1","carts")
catalog = {p["id"]:p for p in rows("s2","products")}
customers = {u["id"] for u in rows("s3","users")}
records, tasks, changes, alerts = [], [], [], []
for cart in carts:
    cid,uid = cart["id"],cart["userId"]
    lines,short,missing = [],[],[]
    total = 0
    if uid not in customers:
        missing.append("customer")
    used = {i["id"] for i in cart["products"]}
    proposed = []
    for item in cart["products"]:
        pid,q = item["id"],item["quantity"]
        product = catalog.get(pid)
        if not product:
            missing.append(pid)
            continue
        total += round(product["price"]*100)*q
        stock = product["stock"]
        line = dict(product=pid,requested=q,stock=stock,covered=min(q,stock),shortage=max(0,q-stock))
        lines.append(line)
        new = pid
        if q>stock:
            options = [p["id"] for p in catalog.values() if p["category"]==product["category"] and p["stock"]>=q and p["id"] not in used]
            new = options[0] if options else None
            used.add(new)
            line["alternative"] = new
            short.append(line)
        proposed.append(dict(id=new,quantity=q))
    if total>100000:
        alerts.append(dict(cart=cid,customer=uid,amount=total/100))
    records.append(dict(cart=cid,customer=uid,units=sum(i["quantity"] for i in cart["products"]),value=total/100 if len(lines)==len(cart["products"]) else None,lines=lines,missing=missing,ready=not short and not missing))
    for issue,details in [("Inventory Exception",short),("Data Exception",missing)]:
        if details:
            tasks.append(dict(key=f"{run_id}:{cid}:{issue}",body=dict(userId=uid,completed=False,todo=f"Cart {cid}, customer {uid}: {issue} {details}")))
    if short and not missing and all(p["id"] for p in proposed):
        changes.append(dict(key=f"{run_id}:{cid}:substitute",id=cid,customer=uid,reason="Replace short items with in-stock alternatives in the same category",shortages=short,body=dict(merge=False,products=proposed)))
result = dict(summary=dict(carts=len(carts),customers=len(customers),products=len(catalog),ready=sum(r["ready"] for r in records),highValue=len(alerts),inventoryExceptions=sum(any(i["shortage"] for i in r["lines"]) for r in records),dataExceptions=sum(bool(r["missing"]) for r in records),units=sum(r["units"] for r in records),value=round(sum(r["value"] or 0 for r in records),2),proposals=len(changes)),records=records,alerts=alerts,tasks=tasks,changes=changes)
"""
REPORT = """
analysis = steps["s4"]
tasks = steps["s5"]
updates = steps["s7"]
checks=[]
def quantities(items):
    return sorted((p["id"],p["quantity"]) for p in items)
for row in updates if isinstance(updates,list) else []:
    expected = [c for c in analysis["changes"] if c["key"]==row["key"]][0]
    checks.append(dict(cart=expected["id"],matches=quantities(expected["body"]["products"])==quantities(row["fresh"]["products"]),status="Simulated"))
result=dict(run=run_id,summary=analysis["summary"],writes="DummyJSON simulations only",tasksCreated=len(tasks) if isinstance(tasks,list) else 0,tasksDeclined=isinstance(tasks,dict),changesDeclined=isinstance(updates,dict),verifiedPersistent=0,checks=checks,exceptions=[r for r in analysis["records"] if not r["ready"]],managementAlerts=analysis["alerts"])
"""
TEMPLATE = dict(
    key="api_fulfilment",
    category="Operations",
    name="Retail fulfilment · API and Python",
    summary="Join public DummyJSON data, flag stock and high-value carts, then review simulated tasks and substitutions separately.",
    mode="sequential",
    trigger={"type": "manual"},
    steps=[
        *[
            dict(
                name="Fetch " + k, type="api", config=dict(method="GET", url="https://dummyjson.com/" + k + "?limit=0")
            )
            for k in ("carts", "products", "users")
        ],
        dict(name="Calculate stock and cart totals", type="code", config=dict(code=ANALYSIS)),
        dict(
            name="Simulate follow-up tasks",
            type="api",
            config=dict(
                method="POST", url="https://dummyjson.com/todos/add", batch=True, **{"from": "s4", "pick": "tasks"}
            ),
        ),
        dict(name="Prepare substitutions", type="code", config=dict(code='steps["s4"]["changes"]')),
        dict(
            name="Simulate and check substitutions",
            type="api",
            config=dict(method="PATCH", url="https://dummyjson.com/carts/{id}", batch=True, verify=True),
        ),
        dict(name="Management report", type="code", config=dict(code=REPORT)),
    ],
)
