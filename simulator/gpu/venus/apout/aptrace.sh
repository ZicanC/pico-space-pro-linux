#!/bin/bash
# AP 输出分解的客体侧记录（gpu-venus.md 8.6）。measure.sh 在 profile 运行就绪之后把它放进共享目录的 cmd/，
# 交互模式的客体脚本以 root 跑一次，输出写到 results/cmd-aptrace.out，记录拷到 results/aptrace.txt。
# 只用内核自带的 ftrace（不装包）：virtio_gpu 命令的入队和应答、sway 的原子提交、Monado/sway 的 unix 套接字发送和
# DRM ioctl、这些线程的调度切换；同一段时间里 Monado 和 sway 各线程的 CPU 时间。
# 时钟 mono = 客体的 CLOCK_MONOTONIC（和 Monado 的指标、帧号日志同一个钟）。
SECS=${APTRACE_SECS:-8}
RES=/run/psl-comptest/results
T=/sys/kernel/tracing
[ -d $T/events ] || mount -t tracefs nodev $T 2>/dev/null
[ -d $T/events ] || T=/sys/kernel/debug/tracing
echo "tracefs=$T"
mp=$(pgrep -x monado-service | head -n1); sp=$(pgrep -x sway | head -n1)
echo "monado=$mp sway=$sp"
for p in $mp $sp; do for t in /proc/$p/task/*; do echo "thread $p $(basename $t) $(cat $t/comm)"; done; done
grep -E 'memfd|shm' /proc/$mp/maps 2>/dev/null | awk '{print $1, $6, $7}' | sort -u | head -n 20 | sed 's/^/monado-map /'
cpu() {
  for p in $mp $sp; do for t in /proc/$p/task/*; do
    s=$(cat $t/stat 2>/dev/null) || continue
    # 去掉 "pid (comm) " 之后第 12、13 个字段是 utime、stime（时钟滴答）
    set -- ${s##*) }
    echo "cpu $p $(basename $t) $(cat $t/comm) ${12} ${13}"
  done; done
}
COMMS='comm ~ "monado*" || comm ~ "vn_wsi*" || comm ~ "sway*" || comm ~ "kworker*"'
echo 0 > $T/tracing_on
echo > $T/trace
echo > $T/kprobe_events
echo mono > $T/trace_clock
echo 32768 > $T/buffer_size_kb
echo 1 > $T/events/virtio_gpu/enable
{
  echo 'p:atomic drm_mode_atomic_ioctl'
  echo 'r:atomic_r drm_mode_atomic_ioctl ret=$retval'
  echo 'p:usend unix_stream_sendmsg len=%x2:u64'
  echo 'p:drmio drm_ioctl cmd=%x1:x32'
  echo 'r:drmio_r drm_ioctl ret=$retval'
} >> $T/kprobe_events
for e in atomic atomic_r usend drmio drmio_r; do
  echo "$COMMS" > $T/events/kprobes/$e/filter
  echo 1 > $T/events/kprobes/$e/enable
done
# 调度切换不过滤：判断客体是否整体停住要看所有 CPU
echo 1 > $T/events/sched/sched_switch/enable
[ -d $T/events/drm/drm_vblank_event_delivered ] && echo 1 > $T/events/drm/drm_vblank_event_delivered/enable
cat $T/kprobe_events
cpu | sed 's/^/start /'
t0=$(cat /proc/uptime)
echo 1 > $T/tracing_on
sleep $SECS
echo 0 > $T/tracing_on
cpu | sed 's/^/end /'
echo "uptime_start=${t0%% *} uptime_end=$(cut -d' ' -f1 /proc/uptime) clk_tck=$(getconf CLK_TCK)"
grep -h -E 'overrun|dropped' $T/per_cpu/cpu*/stats 2>/dev/null | sort | uniq -c
cp $T/trace $RES/aptrace.txt
wc -l < $RES/aptrace.txt
for e in atomic atomic_r usend drmio drmio_r; do echo 0 > $T/events/kprobes/$e/enable; done
echo 0 > $T/events/virtio_gpu/enable
echo 0 > $T/events/sched/sched_switch/enable
[ -d $T/events/drm/drm_vblank_event_delivered ] && echo 0 > $T/events/drm/drm_vblank_event_delivered/enable
echo > $T/kprobe_events
echo "done"
