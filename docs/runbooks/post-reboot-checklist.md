# Post-reboot checklist (k3s nodes, incl. power cuts)

Consolidated 2026-10-15. Run top to bottom after any reboot or power loss of a k3s node, servers first (elitedesk, m720q, m920s). `[[…]]` references point at Claude memory notes.

Run top to bottom after ANY reboot/power loss of a k3s node. Each line = check → fix.

## Before a PLANNED reboot of a Mayastor node (m920s, elitedesk, m720q)

Added 2026-12-01 after a plain `systemctl reboot` of m920s hung for 4 minutes and needed a forced
power-off. Cause: the node's own pods still had Mayastor volumes mounted. At shutdown the storage
engine (io-engine) stops first, the kernel then retries each lost NVMe connection every 10 s
(`nvme nvmeN: Failed reconnect attempt x/198`, up to ~33 min) and the filesystems on them cannot
be unmounted. Seen from outside: power light on, no disk activity, ping answers, SSH gone.
Not yet tested end to end; written from that failure.

0. No Velero backup InProgress; Patroni: the node is not the leader (`curl -sk https://<host>:8008/cluster`), else switch over first.
1. `kubectl drain <node> --ignore-daemonsets --delete-emptydir-data` and wait until no pod with a
   Mayastor PVC is left on it. The drain cordons the node. (m720q: a drain preempts elitedesk pods.)
2. On the node, confirm nothing Mayastor is still attached: `grep -c openebs /sys/class/nvme-subsystem/*/subsysnqn`
   should count 0 subsystems in use, and `grep /dev/nvme.*csi-mayastor /proc/mounts` should be empty.
   **If a volume stays attached** (new pod stuck with "Volume is already exclusively attached to one
   node", kubelet `UnmountDevice … Timed out waiting for '/proc/fs/jbd2/nvmeXnY-8'`): something still
   maps a file on it. Nothing shows in `/proc/*/mountinfo`. In this order:
   1. `sudo fuser -vm /dev/nvmeXnY` on the old node (the multipath HEAD device, not `nvmeXcZnY`).
   2. If it names `alloy`: `kubectl -n monitoring delete pod <prometheus-alloy pod on that node>`. The
      volume detaches within seconds. Cause: Alloy's eBPF profiler maps the binaries of the pods it
      profiles; a pod whose executables live ON its volume must carry the annotation
      `ebpf-profiler.el-jefe.me/enabled: "false"` (pmm and channels-dvr do, since 2026-12-31).
   3. Only if nothing holds it: `sudo nvme disconnect -n nqn.2019-05.io.openebs:<volume uuid>`. This
      logs "Buffer I/O error … lost sync page write" on the old node and raises K8sNodeKernelProblem;
      the filesystem replays its journal on the next mount.
3. Volumes served FROM this node to pods on other nodes stall until it is back (2026-12-01:
   channels-dvr on debian-marmoset, garage-2 on m720q; both single-replica on m920s). They
   reconnect by themselves if the node returns within ~33 min.
4. `sudo systemctl reboot`, then `kubectl uncordon <node>` and run the checklist below.

1. **Node/pods:** `kubectl get nodes` Ready; `kubectl get pods -A | grep -vE 'Running|Completed'` empty; uncordon if a drain preceded the reboot. Pods Failed with `UnexpectedAdmissionError … gpu.intel.com` on GPU nodes → delete the Failed pod object (Deployment recreates).
2. **Mayastor pools FIRST:** `kubectl mayastor -n openebs get pools` all Online — WAIT for pool re-import before touching anything else ([[MEMORY_TOPICS]] io-engine trap). `get volumes` all Online (Degraded right after a nexus republish usually clears in minutes). io-engine 2/2 on all 3 engine nodes.
3. **NVMe-oF dead paths on EVERY consumer node** (dm, neon, elitedesk, m720q, m920s) — pods stay Running on dead volumes ([[mayastor-nvmf-paths-lost-after-target-node-reboot-2026-10-11]]):
   `for s in /sys/class/nvme-subsystem/*; do grep -q openebs $s/subsysnqn && [ $(cat $s/nvme[0-9]*/state 2>/dev/null | grep -c live) = 0 ] && cat $s/subsysnqn; done` → any hit: `kubectl rollout restart` the consuming workload, then delete that node's node-problem-detector pod (stale ReadonlyFilesystem).
4. **🆕 Mayastor control plane moved/restarted?** `kubectl -n openebs get pod -l app=agent-core -o wide` — if agent-core's container restarted or its pod IP changed since api-rest started (`kubectl -n openebs get pod -l app=api-rest -o wide`), run `kubectl -n openebs rollout restart deploy/mayastor-api-rest`. Otherwise api-rest keeps a dead per-service gRPC channel (the app-node `ops` channel is only used by CSI snapshots) and the next CSI snapshot fails with 504 ([[cnpg-snapshot-backups-failed-mayastor-appnode-stall-2026-10-15]]). Same logic for csi-controller if agent-core moved: it reconnects on its own (busy channels), no action.
5. **coredns placement:** `kubectl -n kube-system get pods -l k8s-app=kube-dns -o wide` — all 3 on elitedesk/m720q/m920s; delete any replica on the VPS or a GPU node (descheduler can't evict it) ([[coredns-scale-to-3-2026-05-25]]).
6. **pg-ha (Patroni, servers only):** on m920s, elitedesk or m720q run `sudo timeout 20 pg-ha-ctl list` (never bare `patronictl`: it hangs) — 3 members, one Leader `running`, one Sync Standby + one Replica `streaming`, same TL, Lag 0; leader back on m920s if it was moved for the reboot. After a VPS boot, pg-ha-edge stays locked until `sudo pg-ha-edge-unlock` is run by hand there.
7. **Garage:** `garage status` (from marmoset; its `~/garage.toml` must point at debian-marmoset's LAN address 192.168.50.152:3901, because Garage RPC on tunnel addresses is firewalled) all HEALTHY; `GarageResyncErrors` that persist → `garage block info <hash>`; refs all on deleted versions → `repair --yes block-refs` + `block-rc` ([[reference_garage_resync_errors_stale_block_refs_2026_10_07]]). ASUSTOR after ITS reboot: gluetun dependents need manual `docker start`; re-run S97 if NFS exports got clobbered.
8. **Host units:** wg0 peers (`wg show wg0`), tailscale up, bond0 up (m720q: `interfaces.d/*.bak` glob trap; neon: NM bond0+omr), `vps-edge-bypass.service` active (all 6 home nodes), hugepages 1024 on engine nodes, io-engine wrapper env (500 µs), chrony synced.
   - **m920s:** 🪤 pg-ha PostgreSQL steals io-engine hugepages on boot → `huge_pages=off` must stay; `/proc/cmdline` contains `memmap=64M$0xbee000000` and `memmap=64M$0x7ee000000` (badram fences for the 48 GB layout, predicted not verified: the weak spot did not reproduce unfenced on 2026-12-30) and `/proc/iomem` shows both ranges Reserved; whenever m920s is ALREADY drained for other work, run a short `stressapptest` (10–20 min) before uncordoning, never on the live node (it starves the pods); after ANY DIMM change remove the fences and re-map with an unfenced `stressapptest`, `rapl-pl2-cap.service` active (PL1 65/PL2 80 W), smartd/exporter if still paused, WOL via .link file.
   - **elitedesk:** AQC113 present (`ip link show enp2s0`; boot-code hang = cold AC pull + PCI rescan), BIOS fan floor 40 %, `panel-backlight-off` n/a (desktop).
   - **dm/neon:** `panel-backlight-off.service` active (laptops lit otherwise), lid/sleep masked, DRA/xpumd pods back, `multi-user.target` default.
   - **m720q:** USB SSDs by-id (names reshuffle), smartd running.
9. **Alerts/backups:** Alertmanager quiet except Watchdog/InfoInhibitor + known cosmetic (io-engine OnDelete rollout-stuck); next Velero daily Completed (PartiallyFailed = step 3 was missed).
