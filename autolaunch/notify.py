"""Run report. Replace send() with your messenger."""


def send(text):
    print(text)


def report(cfg, day, live, plan, done, failed, stop, notes):
    m, cur = plan['money'], cfg['currency']
    head = (f'created ad sets: {len(done)} of {len(plan["groups"])}' if live
            else f'planned ad sets: {len(plan["groups"])}, nothing written to Meta')
    out = [f'Autolaunch {day}: {head}',
           f'Yesterday: {m["yesterday"]:.0f} {cur}. Our ad sets may add: {m["booked"]:.0f}. '
           f'Room before this run: {m["room"]:.0f}. Limited by: {m["why"]}']
    if done:
        out.append('They start at account midnight' if cfg['launch']['status'] == 'ACTIVE'
                   else 'They are off. Check them and turn on the ad sets you approve')
    if m['waiting']:
        out.append(f'Waiting from earlier runs: {len(m["waiting"])} ad sets hold budget. Turn them on or delete them')
    for g in plan['groups']:
        out.append(f'  {g.cell} -> {g.account}: {g.lane}, {g.media}, {g.source}: {", ".join(c.key for c in g.items)}')
    out += [f'  not placed {g.cell}: {why}' for g, why in plan['no_room']]
    if plan['skipped']:
        out.append('Creatives skipped: ' + ', '.join(f'{k} - {n}' for k, n in plan['skipped'].most_common()))
    out += [f'  failed {name}: {e[:200]}' for name, e in failed]
    out += [f'  {n}' for n in plan['notes'] + notes]
    if stop:
        out.append(f'STOPPED: {stop}. Remaining ad sets were not started.')
    return '\n'.join(out)
