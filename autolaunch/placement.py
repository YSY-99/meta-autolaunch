"""Where each ad set goes: the cell's least loaded account that has room."""


def place(cfg, groups, open_accounts, made_by_account, page_room):
    """Sets .account on each group. -> (placed, [(group, reason)]).

    open_accounts: {cell: accounts it may use now}. page_room: {page_id: ads that still fit | None if there is no limit}.
    """
    load, room = dict(made_by_account), dict(page_room)
    ok, skipped = [], []
    for g in groups:
        fits = []
        for a in open_accounts[g.cell]:
            left = room[cfg['accounts'][a]['page_id']]
            if load.get(a, 0) < cfg['accounts'][a]['groups_per_day'] and (left is None or left >= len(g.items)):
                fits.append(a)
        if not fits:
            skipped.append((g, "no room: groups_per_day of the account or the page's ad limit is used up"))
            continue
        g.account = min(fits, key=lambda a: (load.get(a, 0) / cfg['accounts'][a]['weight'], a))
        load[g.account] = load.get(g.account, 0) + 1
        page = cfg['accounts'][g.account]['page_id']
        if room[page] is not None:
            room[page] -= len(g.items)
        ok.append(g)
    return ok, skipped
