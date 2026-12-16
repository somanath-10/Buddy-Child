def merge_intervals(intervals):
    """Merge overlapping or touching [start, end] intervals without changing the input."""
    intervals.sort()
    merged = []
    for start, end in intervals:
        if merged and start < merged[-1][1]:
            merged[-1][1] = end
        else:
            merged.append([start, end])
    return merged
