//go:build !linux

package library

func hostCapacity(string) (int64, int64) { return -1, -1 }
