package library

import (
	"bytes"
	"image/jpeg"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestPreviewLifecycle(t *testing.T) {
	l := openTest(t, t.TempDir())
	dav(t, l)
	must(t, l.Configure(t.Context(), config("FIRST", "instant", true)))
	v := importTest(t, l, newSample(t, "clip.webm"))
	if !v.HasPreview || !v.HasSheet || v.FPS != 24 || v.BitRate == 0 {
		t.Fatalf("missing media extras %+v", v)
	}
	step(t, l, morning, true)
	if jobFor(t, l, v.ID).State != "remote" {
		t.Fatal("not released")
	}
	h := handler(t, l)
	for _, name := range []string{"/preview/", "/storyboard/"} {
		w := httptest.NewRecorder()
		h.ServeHTTP(w, httptest.NewRequest("GET", name+v.ID, nil))
		if w.Code != 401 || get(h, name+"bad", "").Code != 404 {
			t.Fatal("preview access")
		}
		w = get(h, name+v.ID, "")
		if w.Code != 200 || w.Header().Get("Cache-Control") != "private, no-store" {
			t.Fatal(w.Code)
		}
		if name == "/preview/" {
			partial := get(h, name+v.ID, "bytes=4-7")
			if partial.Code != 206 || partial.Body.String() != "ftyp" {
				t.Fatal("preview ranges")
			}
			file := filepath.Join(t.TempDir(), "teaser.mp4")
			must(t, os.WriteFile(file, w.Body.Bytes(), 0600))
			clip, err := inspect(t.Context(), file)
			must(t, err)
			if clip.Width != 384 || clip.Height != 216 || clip.Audio != "" || clip.Duration > 3100 || clip.Duration < 2900 {
				t.Fatal(clip)
			}
		} else {
			cfg, err := jpeg.DecodeConfig(w.Body)
			must(t, err)
			if cfg.Width != 640 || cfg.Height != 270 {
				t.Fatal(cfg)
			}
		}
	}
}

func TestPreviewProbe(t *testing.T) {
	data := []byte(`{"format":{"format_name":"mp4","duration":"N/A","bit_rate":"65000"},"streams":[{"codec_type":"video","disposition":{"attached_pic":1}},{"codec_type":"audio","codec_name":"aac","sample_rate":"48000","channels":2},{"codec_type":"video","codec_name":"h264","width":1920,"height":1080,"avg_frame_rate":"0/0","r_frame_rate":"30000/1001","duration":"10.2","side_data_list":[{"rotation":-90}]}]}`)
	v, e := parseProbe(data, "")
	must(t, e)
	if v.FPS != 29.97 || v.Width != 1080 || v.Height != 1920 || v.Audio != "aac" || v.Channels != 2 || v.Hz != 48000 || v.BitRate != 65000 || v.Duration != 10200 {
		t.Fatal(v)
	}
	if _, e = parseProbe([]byte(`{"streams":[{"codec_type":"audio"}]}`), ""); e == nil {
		t.Fatal("audio only accepted")
	}
}

func TestPreviewLongAndShort(t *testing.T) {
	for sec, n := range map[float64]int{0: 0, .9: 1, 6: 2, 10: 3, 31: 4} {
		starts, each := teaserPlan(sec)
		if len(starts) != n {
			t.Fatal(starts)
		}
		for _, s := range starts {
			if s < 0 || s+each > sec {
				t.Fatal("out of bounds")
			}
		}
	}
	f := filepath.Join(t.TempDir(), "long.mp4")
	if out, e := exec.Command("ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=size=120x160:rate=5", "-f", "lavfi", "-i", "sine=frequency=660", "-t", "62", "-threads", "1", "-c:v", "mpeg4", "-c:a", "aac", f).CombinedOutput(); e != nil {
		t.Fatalf("fixture %s", out)
	}
	v := importTest(t, openTest(t, t.TempDir()), f)
	if !v.HasSheet || !v.HasPreview || v.Audio != "aac" || v.Hz == 0 || v.Channels != 1 {
		t.Fatal(v)
	}
}

func TestPreviewMigration(t *testing.T) {
	root := t.TempDir()
	l := openTest(t, root)
	path := newSample(t, "video.webm")
	v := importTest(t, l, path)
	_, err := l.db.Exec("DROP TABLE previews;PRAGMA user_version=6")
	must(t, err)
	must(t, l.Close())
	l = openTest(t, root)
	h := handler(t, l)
	data, err := os.ReadFile(path)
	must(t, err)
	if !bytes.Equal(get(h, "/play/"+v.ID, "").Body.Bytes(), data) || get(h, "/preview/"+v.ID, "").Code != 404 {
		t.Fatal("legacy playback")
	}
	if next := importTest(t, l, path); next.ID != v.ID || !next.HasPreview || !next.HasSheet {
		t.Fatal("reimport")
	}
}

func TestPreviewRemoteBackfill(t *testing.T) {
	l := openTest(t, t.TempDir())
	d := dav(t, l)
	must(t, l.Configure(t.Context(), config("FIRST", "instant", true)))
	path := newSample(t, "old.webm")
	v := importTest(t, l, path)
	step(t, l, morning, true)
	before := jobFor(t, l, v.ID)
	_, err := l.db.Exec("DELETE FROM previews WHERE video=?", v.ID)
	must(t, err)
	next := importTest(t, l, path)
	if !next.HasPreview || !next.HasSheet || next.FPS != 24 {
		t.Fatal("missing backfill")
	}
	if _, err = os.Stat(filepath.Join(l.files, v.ID)); !os.IsNotExist(err) {
		t.Fatal("released original restored")
	}
	step(t, l, morning, false)
	if before != jobFor(t, l, v.ID) || d.writes() != 1 {
		t.Fatal("changed archive")
	}
}
