package meter

import (
	"bytes"
	"io"
	"testing"
	"testing/synctest"
	"time"
)

func TestResumeThroughputAndIdle(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		var tracker Tracker
		ctx := Track(t.Context(), &tracker)
		Begin(ctx, "upload")
		Restore(ctx, 1024)
		time.Sleep(2 * time.Second)
		src := bytes.NewReader(make([]byte, 4096))
		for range 2 {
			if _, err := io.Copy(io.Discard, Section(ctx, src, 1024, 2048)); err != nil {
				t.Fatal(err)
			}
		}
		_, total, rate, idle, resumed := tracker.Progress(time.Now())
		if total != 3072 || rate != 1024 || idle != 0 || resumed != 1024 {
			t.Fatal(total, rate, idle, resumed)
		}
		child, r, stop := Part(ctx, src, 1024, 2048)
		defer stop()
		time.Sleep(80 * time.Second)
		if _, err := r.Read(make([]byte, 32)); err != nil {
			t.Fatal(err)
		}
		time.Sleep(20 * time.Second)
		if child.Err() != nil {
			t.Fatal("live retry canceled")
		}
		if _, _, rate, idle, _ := tracker.Progress(time.Now()); rate != 0 || idle != 100 {
			t.Fatal(rate, idle)
		}
		time.Sleep(71 * time.Second)
		synctest.Wait()
		if child.Err() == nil || ctx.Err() != nil {
			t.Fatal("idle cancellation must affect this attempt only")
		}
		Begin(ctx, "verify")
		if _, total, rate, idle, resumed := tracker.Progress(time.Now()); total+rate+idle+resumed != 0 {
			t.Fatal("stale progress")
		}
	})
}
