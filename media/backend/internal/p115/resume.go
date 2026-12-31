package p115

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/meter"
	"github.com/aliyun/aliyun-oss-go-sdk/oss"
)

// ResumeStore is scoped to a single verified file and immutable destination.
// Nil data clears an expired upload. Temporary OSS credentials are never saved.
type ResumeStore interface {
	Load(context.Context) ([]byte, error)
	Save(context.Context, []byte) error
}
type resumeKey struct{}

func WithResume(ctx context.Context, s ResumeStore) context.Context {
	return context.WithValue(ctx, resumeKey{}, s)
}
func sessionStore(ctx context.Context) ResumeStore {
	s, _ := ctx.Value(resumeKey{}).(ResumeStore)
	return s
}

type checkpoint struct {
	Ticket   ticket
	UploadID string
}

func loadTicket(ctx context.Context) (*ticket, error) {
	s := sessionStore(ctx)
	if s == nil {
		return nil, nil
	}
	raw, err := s.Load(ctx)
	if err != nil || raw == nil {
		return nil, err
	}
	var c checkpoint
	if json.Unmarshal(raw, &c) != nil || c.UploadID == "" || c.Ticket.Status != 1 {
		return nil, ErrWebConflict
	}
	c.Ticket.resumeID = c.UploadID
	return &c.Ticket, nil
}

func beginParts(ctx context.Context, b *oss.Bucket, t *ticket, size, width int64, opts ...oss.Option) (oss.InitiateMultipartUploadResult, []oss.UploadPart, error) {
	job := oss.InitiateMultipartUploadResult{Bucket: t.Bucket, Key: t.Object, UploadID: t.resumeID}
	s := sessionStore(ctx)
	if job.UploadID != "" {
		parts, err := confirmedParts(ctx, b, job, size, width)
		var se oss.ServiceError
		if errors.As(err, &se) && se.StatusCode == http.StatusNotFound && se.Code == "NoSuchUpload" && s != nil {
			// Do not initiate a new write here. The scheduler rechecks the final object.
			if clear := s.Save(ctx, nil); clear != nil {
				return job, nil, clear
			}
		}
		if err == nil {
			meter.Restore(ctx, min(size, int64(len(parts))*width))
		}
		return job, parts, err
	}
	start, cancel := context.WithTimeout(ctx, time.Minute)
	defer cancel()
	job, err := b.InitiateMultipartUpload(t.Object, append(opts, oss.WithContext(start))...)
	if err != nil {
		return job, nil, err
	}
	if job.UploadID == "" || job.Bucket != t.Bucket || job.Key != t.Object {
		return job, nil, ErrWebConflict
	}
	if s != nil {
		raw, e := json.Marshal(checkpoint{*t, job.UploadID})
		if e == nil {
			e = s.Save(ctx, raw)
		}
		if e != nil {
			cleanup, stop := context.WithTimeout(context.WithoutCancel(ctx), 15*time.Second)
			defer stop()
			_ = b.AbortMultipartUpload(job, oss.WithContext(cleanup))
			return job, nil, e
		}
	}
	return job, nil, nil
}

// Sequential uploads admit exactly one contiguous prefix. Listing the server
// also recovers a part acknowledged immediately before the process exited.
func confirmedParts(ctx context.Context, b *oss.Bucket, job oss.InitiateMultipartUploadResult, size, width int64) ([]oss.UploadPart, error) {
	var parts []oss.UploadPart
	for {
		page, cancel := context.WithTimeout(ctx, time.Minute)
		res, err := b.ListUploadedParts(job, oss.PartNumberMarker(len(parts)), oss.UserAgentHeader(ossAgent), oss.WithContext(page))
		cancel()
		if err != nil {
			return nil, err
		}
		if res.Bucket != job.Bucket || res.Key != job.Key || res.UploadID != job.UploadID {
			return nil, ErrWebConflict
		}
		for _, p := range res.UploadedParts {
			left := size - int64(len(parts))*width
			if left <= 0 || p.PartNumber != len(parts)+1 || p.ETag == "" || int64(p.Size) != min(width, left) {
				return nil, ErrWebConflict
			}
			parts = append(parts, oss.UploadPart{PartNumber: p.PartNumber, ETag: p.ETag})
		}
		if !res.IsTruncated {
			return parts, nil
		}
		if len(res.UploadedParts) == 0 || res.NextPartNumberMarker != strconv.Itoa(len(parts)) {
			return nil, ErrWebConflict
		}
	}
}
