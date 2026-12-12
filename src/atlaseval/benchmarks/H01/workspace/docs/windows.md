# Maintenance windows

Input is a list of pairs of integer endpoints (start, end). Times may be negative.
A window includes its start and excludes its end. Return a new list of tuples
sorted by start, merging any windows that overlap, including nested windows.
Preserve windows that only touch, such as (1, 3) and (3, 5).
Ignore zero-length windows and raise ValueError for any end before its start.
Do not modify the input list.
