"""Compile static pairs to PUT descriptors, without routes or timestamps."""

from wse_model.noc.direct import validate


def image(net, batches, delay):
    validate(batches, delay)
    words = [
        net.columns,
        int(net.horizontal_first),
        net.node_capacity,
        net.payload,
        net.hop,
        net.write,
        net.g_stride,
        len(batches),
    ]
    for i, batch in enumerate(batches):
        words.append(len(batch) - 1)
        for lane, (src, dst) in enumerate(batch):
            final = i == len(batches) - 1 and lane == len(batch) - 1
            words.extend((src, net.address(dst), delay if final else 0))
    return " ".join(map(str, words)) + "\n"
