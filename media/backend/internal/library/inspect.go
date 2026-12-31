package library

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"image/jpeg"
	"math"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"time"
)

// Restrict local imports to self-contained video containers. Never resolve
// a playlist, user URL or external reference from a media file.
func inputFlags(path string) []string {
	protocols := "file"
	// Imports always have absolute paths. Only the per-job reader supplies URLs.
	if strings.HasPrefix(path, relayPrefix) {
		protocols = "http,tcp"
	}
	return []string{"-v", "error", "-protocol_whitelist", protocols, "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm", "-threads", "1"}

}

type limited struct{ buf bytes.Buffer }

func (w *limited) Write(b []byte) (int, error) {
	if w.buf.Len()+len(b) > 2<<20 {
		return 0, errors.New("output too large")
	}
	return w.buf.Write(b)
}

func command(ctx context.Context, name string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(ctx, 45*time.Second)
	defer cancel()
	c := exec.CommandContext(ctx, name, args...)
	// Keep server credentials and ambient FFREPORT settings out of child processes.
	c.Env = []string{}
	for _, k := range []string{"PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR"} {
		if v, ok := os.LookupEnv(k); ok {
			c.Env = append(c.Env, k+"="+v)
		}
	}
	var w limited
	c.Stdout = &w
	if err := c.Run(); err != nil {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		if errors.Is(err, exec.ErrNotFound) {
			return nil, fmt.Errorf("%s unavailable", name)
		}
		return nil, fmt.Errorf("%s failed", name)
	}
	return w.buf.Bytes(), nil
}

func inspect(ctx context.Context, path string) (Video, error) {
	args := inputFlags(path)
	data, err := command(ctx, "ffprobe", append(args, "-show_entries", "format=format_name,duration,bit_rate:stream=codec_type,codec_name,width,height,duration,avg_frame_rate,r_frame_rate,channels,sample_rate:stream_disposition=attached_pic,timed_thumbnails,still_image:stream_side_data=rotation", "-of", "json", "-i", path)...)
	if err != nil {
		return Video{}, err
	}
	return parseProbe(data, path)
}

func parseProbe(data []byte, path string) (Video, error) {
	var p struct {
		Streams []struct {
			Type        string `json:"codec_type"`
			Average     string `json:"avg_frame_rate"`
			Rate        string `json:"r_frame_rate"`
			Hz          string `json:"sample_rate"`
			Channels    int
			Disposition struct {
				Cover int `json:"attached_pic"`
				Thumb int `json:"timed_thumbnails"`
				Still int `json:"still_image"`
			}
			Side          []struct{ Rotation int } `json:"side_data_list"`
			Codec         string                   `json:"codec_name"`
			Width, Height int
			Duration      string
		}
		Format struct {
			BitRate  string `json:"bit_rate"`
			Name     string `json:"format_name"`
			Duration string
		}
	}
	if json.Unmarshal(data, &p) != nil {
		return Video{}, errors.New("missing video stream")
	}
	var v Video
	index := -1
	for i, s := range p.Streams {
		if s.Type == "video" && index < 0 && s.Disposition.Cover == 0 && s.Disposition.Thumb == 0 && s.Disposition.Still == 0 {
			index = i
		}
		if s.Type == "audio" && v.Audio == "" {
			v.Audio = s.Codec
			v.Channels = s.Channels
			if hz, err := strconv.Atoi(s.Hz); err == nil && hz > 0 {
				v.Hz = hz
			}
		}
	}
	if index < 0 {
		return Video{}, errors.New("missing video stream")
	}
	s := p.Streams[index]
	if s.Width <= 0 || s.Height <= 0 || s.Width > 16384 || s.Height > 16384 || s.Codec == "" {
		return Video{}, errors.New("invalid dimensions or codec")
	}
	v.Width, v.Height, v.Codec = s.Width, s.Height, s.Codec
	for _, side := range s.Side {
		if side.Rotation%180 == 90 || side.Rotation%180 == -90 {
			v.Width, v.Height = v.Height, v.Width
			break
		}
	}
	for _, rate := range []string{s.Average, s.Rate} {
		a, b, _ := strings.Cut(rate, "/")
		n, ne := strconv.ParseUint(a, 10, 32)
		d, de := strconv.ParseUint(b, 10, 32)
		if ne == nil && de == nil && d > 0 && n > 0 && n <= 1000*d {
			v.FPS = math.Round(float64(n)*100/float64(d)) / 100
			break
		}
	}
	if bits, e := strconv.ParseInt(p.Format.BitRate, 10, 64); e == nil && bits > 0 {
		v.BitRate = bits
	}
	for _, d := range []string{p.Format.Duration, s.Duration} {
		if sec, e := strconv.ParseFloat(d, 64); e == nil && sec > 0 && sec < 1e10 {
			v.Duration = int64(math.Round(sec * 1000))
			break
		}
	}
	switch {
	case strings.Contains(p.Format.Name, "mp4"):
		v.MIME = "video/mp4"
	case strings.Contains(p.Format.Name, "matroska"):
		v.MIME = "video/x-matroska"
		if strings.HasPrefix(path, relayPrefix) {
			return v, nil
		} // Keep the indexed MIME.
		f, e := os.Open(path)
		if e != nil {
			return Video{}, e
		}
		defer f.Close()
		var header [4096]byte
		n, _ := f.Read(header[:])
		if bytes.Contains(header[:n], []byte("\x42\x82\x84webm")) {
			v.MIME = "video/webm"
		}
	default:
		return Video{}, errors.New("unsupported container")
	}
	return v, nil
}

func poster(ctx context.Context, path string, duration int64) []byte {
	for _, ms := range []int64{min(duration/10, 10000), 0} {
		args := append([]string{"-nostdin"}, inputFlags(path)...)
		args = append(args, "-ss", fmt.Sprintf("%.3f", float64(ms)/1000), "-i", path, "-map", "0:V:0", "-frames:v", "1", "-vf", "scale=640:640:force_original_aspect_ratio=decrease", "-threads", "1", "-c:v", "mjpeg", "-q:v", "4", "-f", "image2pipe", "pipe:1")
		data, err := command(ctx, "ffmpeg", args...)
		if err == nil {
			cfg, e := jpeg.DecodeConfig(bytes.NewReader(data))
			if e == nil && cfg.Width <= 640 && cfg.Height <= 640 {
				return data
			}
		}
		if ms == 0 || ctx.Err() != nil {
			break
		}
	}
	return nil
}
