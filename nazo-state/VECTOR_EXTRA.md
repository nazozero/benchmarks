# Incremental vector measurements

Use Linux, Python 3.12, NumPy, h5py, PyArrow, curl, Rust and OpenSSL. Prepare before renting the runner. Use the same physical CPU allocation as the signed baseline. The baseline directory contains the verified unsplit public GloVe files. The prior lock is the original private installation receipt. Keep private keys and installation paths off Pages.

    python3 -B vector_extra.py prepare work --data data
    python3 -B vector_extra.py run work --data data --baseline seven --prior-lock vector-lock.json --ordinary ordinary/COMPLETE.json --hours 5
    python3 -B vector_extra.py review work --data data --baseline seven

Only run starts services. Run the ordinary suite separately first. Pass its signed completion file to count from its measured start, otherwise the budget starts on first vector run. The timer interrupts unfinished work, with additional time possible for process cleanup. It does not guarantee completion. Repeat with the same directory to resume signed builds. Without a baseline all services enter GloVe. A changed executable, module or argument requires remeasurement. Supply --services for a custom vector_run service configuration.

The supplement uses Qdrant arXiv InstructorXL part 00 (50,000 titles) and the first 512 vectors of part 01. One CPU tier, single and maximum configured query concurrency, three fresh builds, four rounds per build and controls after rounds 3 and 9. Each round uses the 384 held-out queries once. The first 128 select the first EF reaching 95% calibration recall, or the highest recall observed. Report actual held-out recall even when below target. Default Top-10 is shared when selected. Top-100 and the 10% native filter use default search settings. Filter membership is every tenth row. Unsupported adapters are excluded from filtered comparisons.

Mixed traffic runs last on one connection. Each window alternates 38 searches with two writes ten times. Five vector swaps are undone in the second half. Hits are checked against the current permutation and the restored source is read back. The signed supplement is separate from the original GloVe report. Never publish the raw working directory.
