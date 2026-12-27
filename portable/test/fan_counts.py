"""Independent closed-form counts for the balanced edit series."""


def counts(width, size, kind, stable, split):
    consumers = unchanged = nested = 0
    if kind == "mixed":
        consumers = sum(i % 5 == 1 for i in range(size))
        unchanged = sum(i % 5 == 2 for i in range(size))
        nested = size // 5
    elif kind == "sweep":
        unchanged = stable
    else:
        assert kind == "types"
    new_a = size - consumers
    skips = (width - 1) * consumers + width * unchanged * split
    new_readers = width * size - skips
    retained = width if split and unchanged else (width - 1 if consumers else 0)
    files = 8 * (width + 1) * size + 4 * nested
    return dict(roots=size, newA=new_a, producers=new_a + int(consumers > 0),
                newConsumers=new_readers, slots=new_readers + retained, files=files, declarations=files // 4)


def check_counts(batch, stats, split):
    want = counts(batch.width, batch.size, batch.kind, batch.stable, split)
    assert want.items() <= stats.items(), (want, stats)
