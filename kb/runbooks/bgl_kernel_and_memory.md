# Blue Gene/L Kernel & Memory Troubleshooting Runbook

## Data TLB & Instruction TLB Interrupts
When compute nodes emit `data TLB error interrupt` or `instruction TLB error` under the KERNEL subsystem, inspect whether the interrupt clusters on a single compute card or spreads across multiple midplanes. Cross-reference neighboring RAS events via `get_context` before attributing the fault to hardware degradation versus invalid user memory mapping.

## DDR ECC Scrubbing & Cache Parity Faults
Recurring `corrected DDR errors`, `L3 EDRAM error`, or `L1/L2 cache parity` alerts signal progressive DIMM or cache cell wear. Use `log_stats` over the full corpus window to measure whether error counts are spiking over time, and schedule proactive node draining when uncorrectable errors follow a burst of single-bit corrections.

## Kernel Termination & RTS Panic
Events labeled with `rts panic`, `program interrupt`, or `data storage interrupt` indicate an abnormal compute-kernel halt caused by illegal instructions, null dereferences, or memory access violations. Always cite both the fatal line ID and neighboring initialization records before recommending job resubmission.
