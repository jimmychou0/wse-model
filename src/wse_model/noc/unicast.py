"""Independent beat-level reference for contiguous point-to-point transfers."""


def stations(source, destination, columns, horizontal_first=True):
    y, x = divmod(source, columns)
    row, col = divmod(destination, columns)
    path = [source]
    for horizontal in (horizontal_first, not horizontal_first):
        if horizontal:
            while x != col:
                x += 1 if x < col else -1
                path.append(y * columns + x)
        else:
            while y != row:
                y += 1 if y < row else -1
                path.append(y * columns + x)
    return path


def reserve(busy, path, ready, beats, hop):
    """Try every injection cycle against individual station samples."""
    uses = [(node, i * hop + beat) for i, node in enumerate(path) for beat in range(beats)]
    start = ready
    while any((node, start + offset) in busy for node, offset in uses):
        start += 1
    busy.update((node, start + offset) for node, offset in uses)
    return start
