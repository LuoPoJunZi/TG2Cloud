package library

import (
	"bytes"
	"context"
	"database/sql"
	"fmt"
	"image"
	"image/draw"
	"image/jpeg"
	"math"
	"strings"
	"time"
)

// Adapted from nianzhibai/91 backend/internal/preview/ffmpeg.go
// (2aeceecb168892596025fbfe17f2dfb5de2bddb0), buildTeaserPlan and
// pickSegmentStarts. Copyright (c) 2026 nianzhibai. MIT: ../drivelogin/LICENSE.
func teaserPlan(seconds float64) ([]float64, float64) {
	if seconds <= 0 {
		return nil, 0
	}
	each := min(3.0, seconds)
	if seconds >= 30 {
		var starts []float64
		for _, fraction := range []float64{.15, .38, .62, .85} {
			starts = append(starts, min(seconds*fraction, seconds-each-1))
		}
		return starts, each
	}
	n := min(3, int(math.Floor(seconds/each)))
	last := seconds - each
	first := min(seconds*.1, last)
	starts := make([]float64, n)
	for i := range starts {
		starts[i] = first + (last-first)*float64(i)/float64(max(1, n-1))
	}
	return starts, each
}

func previewInput(args []string, path string, at float64) []string {
	args = append(args, inputFlags(path)...)
	return append(args, "-ss", fmt.Sprintf("%.6f", at), "-i", path)
}

func teaser(ctx context.Context, path string, seconds float64) []byte {
	starts, each := teaserPlan(seconds)
	if len(starts) == 0 {
		return nil
	}
	args := []string{"-nostdin", "-filter_complex_threads", "1"}
	var filters, inputs strings.Builder
	for i, at := range starts {
		args = previewInput(args, path, at)
		fmt.Fprintf(&filters, "[%d:V:0]trim=duration=%.6f,setpts=PTS-STARTPTS,fps=12,scale=384:216:force_original_aspect_ratio=decrease,pad=384:216:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v%d];", i, each, i)
		fmt.Fprintf(&inputs, "[v%d]", i)
	}
	graph := filters.String() + inputs.String() + fmt.Sprintf("concat=n=%d:v=1:a=0[out]", len(starts))
	args = append(args, "-filter_complex", graph, "-map", "[out]", "-an", "-map_metadata", "-1", "-map_chapters", "-1", "-threads", "1", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-maxrate", "480k", "-bufsize", "960k", "-g", "12", "-t", "12", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1")
	b, err := command(ctx, "ffmpeg", args...)
	if err != nil || len(b) < 12 || string(b[4:8]) != "ftyp" || !bytes.Contains(b, []byte("mdat")) {
		return nil
	}
	return b
}

const tileFilter = "scale=160:90:force_original_aspect_ratio=decrease,pad=160:90:(ow-iw)/2:(oh-ih)/2,setsar=1"

func frame(ctx context.Context, path string, at float64, filter string) []byte {
	args := previewInput([]string{"-nostdin"}, path, at)
	b, err := command(ctx, "ffmpeg", append(args, "-map", "0:V:0", "-frames:v", "1", "-vf", filter, "-threads", "1", "-c:v", "mjpeg", "-q:v", "4", "-f", "image2pipe", "pipe:1")...)
	if err != nil {
		return nil
	}
	return b
}

// Sample the entire timeline, not just the teaser. For long videos use
// indexed seeks so the cost does not scale with the number of decoded frames.
func storyboard(ctx context.Context, path string, seconds float64) []byte {
	if seconds <= 0 {
		return nil
	}
	if seconds <= 60 {
		data := frame(ctx, path, 0, fmt.Sprintf("fps=%.9f,", 12/seconds)+tileFilter+",tile=4x3")
		if cfg, err := jpeg.DecodeConfig(bytes.NewReader(data)); err == nil && cfg.Width == 640 && cfg.Height == 270 {
			return data
		}
		return nil
	}
	sheet := image.NewRGBA(image.Rect(0, 0, 640, 270))
	for i := 0; i < 12; i++ {
		if ctx.Err() != nil {
			return nil
		}
		b := frame(ctx, path, seconds*(float64(i)+.5)/12, tileFilter)
		im, err := jpeg.Decode(bytes.NewReader(b))
		if err != nil || im.Bounds().Dx() != 160 || im.Bounds().Dy() != 90 {
			return nil
		}
		x, y := i%4*160, i/4*90
		draw.Draw(sheet, image.Rect(x, y, x+160, y+90), im, image.Point{}, draw.Src)
	}
	var out bytes.Buffer
	if jpeg.Encode(&out, sheet, nil) != nil {
		return nil
	}
	return out.Bytes()
}

// Concurrent Bot deliveries share one optional FFmpeg job per process.
var previewSlot = make(chan struct{}, 1)

func previews(ctx context.Context, path string, v Video) (clip, sheet []byte) {
	if v.Duration <= 0 {
		return nil, nil
	}
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	select {
	case previewSlot <- struct{}{}:
		defer func() { <-previewSlot }()
	case <-ctx.Done():
		return nil, nil
	}
	seconds := float64(v.Duration) / 1000
	if !v.HasSheet {
		sheet = storyboard(ctx, path, seconds)
	}
	if !v.HasPreview && ctx.Err() == nil {
		clip = teaser(ctx, path, seconds)
	}
	return
}

func savePreview(ctx context.Context, tx *sql.Tx, v Video, clip, sheet []byte) error {
	_, err := tx.ExecContext(ctx, `INSERT INTO previews(video,fps,bitrate,audio,channels,hz,clip,sheet)
 VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(video) DO UPDATE SET
 clip=coalesce(previews.clip,excluded.clip), sheet=coalesce(previews.sheet,excluded.sheet),
 fps=coalesce(nullif(previews.fps,0),excluded.fps), bitrate=coalesce(nullif(previews.bitrate,0),excluded.bitrate),
 audio=coalesce(nullif(previews.audio,''),excluded.audio), channels=coalesce(nullif(previews.channels,0),excluded.channels),
 hz=coalesce(nullif(previews.hz,0),excluded.hz)`, v.ID, v.FPS, v.BitRate, v.Audio, v.Channels, v.Hz, clip, sheet)
	return err
}
