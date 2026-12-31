package library

import (
	"os"
	"strconv"
	"strings"
	"syscall"
)

func hostCapacity(path string) (disk, mem int64) {
	disk, mem = -1, -1
	var fs syscall.Statfs_t
	if syscall.Statfs(path, &fs) == nil {
		disk = int64(fs.Bavail) * int64(fs.Bsize)
	}
	data, _ := os.ReadFile("/proc/meminfo")
	for _, line := range strings.Split(string(data), "\n") {
		if f := strings.Fields(line); len(f) == 3 && f[0] == "MemAvailable:" {
			if n, e := strconv.ParseInt(f[1], 10, 64); e == nil {
				mem = n * 1024
			}
			break
		}
	}
	read := func(file string) (int64, error) {
		b, e := os.ReadFile("/sys/fs/cgroup/memory." + file)
		if e != nil {
			return 0, e
		}
		return strconv.ParseInt(strings.TrimSpace(string(b)), 10, 64)
	}
	limit, e := read("max")
	used, e2 := read("current")
	if e == nil && e2 == nil && limit > 0 && (mem < 0 || mem > limit-used) {
		mem = max(0, limit-used)
	}
	return
}
