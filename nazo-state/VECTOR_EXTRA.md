# Incremental vector measurements

Use Linux, Python 3.12, NumPy, h5py, PyArrow, curl, Rust and OpenSSL. Prepare before renting the runner. Use the same physical CPU allocation as the signed baseline. The baseline directory contains the verified unsplit public GloVe files. The prior lock is the original private installation receipt. Keep private keys and installation paths off Pages.

    python3 -B vector_extra.py prepare work --data data
    python3 -B vector_extra.py run work --data data --baseline seven --prior-lock vector-lock.json --ordinary ordinary/COMPLETE.json --hours 5
    python3 -B vector_extra.py review work --data data --baseline seven

Only run starts services. Run the ordinary suite separately first. Pass its signed completion file to count from its measured start, otherwise the budget starts on first vector run. The timer interrupts unfinished work, with additional time possible for process cleanup. It does not guarantee completion. Repeat with the same directory to resume signed builds. Without a baseline all services enter GloVe. A changed executable, module or argument requires remeasurement. Supply --services for a custom vector_run service configuration.

The supplement uses Qdrant arXiv InstructorXL part 00 (50,000 titles) and the first 512 vectors of part 01. One CPU tier, single and maximum configured query concurrency, three fresh builds, four rounds per build and controls after rounds 3 and 9. In v2 every read worker repeats complete rotated passes of the same shuffled 384 held-out queries for at least three seconds, with at least 3,072 total queries per window. Mixed windows repeat complete 380-query cycles until both limits hold. Both A/A controls use these same rules. The original v1 short-window results are not pooled with v2. The first 128 select the first EF reaching 95% calibration recall, or the highest recall observed. Report actual held-out recall even when below target. Default Top-10 is shared when selected. Top-100 and the 10% native filter use default search settings. Filter membership is every tenth row. Unsupported adapters are excluded from filtered comparisons.

Mixed traffic runs last on one connection. Each cycle alternates 38 searches with two writes ten times. Five vector swaps are undone in the second half. Hits are checked against the current permutation and the restored source is read back. The signed supplement is separate from the original GloVe report. Never publish the raw working directory.

## Replaying the published seven-service supplement

Download the [arXiv archive](https://nazozero.github.io/benchmarks/resp/arxiv768.zip) and compare its SHA-256 with RELEASE in vector_bundle.py. Extract into a fresh work directory. Put the unsplit GloVe files, including SUBSET and readiness signatures and timestamp tokens, in seven/. Run the prepare and review commands above, omitting run. The GloVe companion has only KeyDB capability checks. Its four unsupported records contribute no performance rows.

The first runner recorded an error when the capability-only companion had no numerical measurements. The original signed companion and supplementary results are unchanged. Review verifies the entire signed job order and distinguishes capability-only evidence from measurement reports. The supplement covers 42 query configurations and six mixed update series. Only five adapters completed native filtering. No scores are inferred for missing interfaces.
