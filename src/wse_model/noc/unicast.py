"""Independent XY path and row fragmentation references for PGAS PUTs."""


def stations(source, destination, columns):
    y, x = divmod(source, columns)
    row, col = divmod(destination, columns)
    path = [source]
    while x != col:
        x += 1 if x < col else -1
        path.append(y * columns + x)
    while y != row:
        y += 1 if y < row else -1
        path.append(y * columns + x)
    return path


def fragments(rows, row_bytes, payload):
    """Yield packed byte offsets and lengths without crossing row boundaries."""
    for row in range(rows):
        for col in range(0, row_bytes, payload):
            yield row * row_bytes + col, min(row_bytes - col, payload)
