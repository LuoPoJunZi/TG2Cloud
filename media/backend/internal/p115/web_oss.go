// Adapted from nianzhibai/91 backend/internal/drives/p115/{upload,multipart}.go
// at 2aeceecb168892596025fbfe17f2dfb5de2bddb0. Copyright (c) 2026 nianzhibai.
// MIT license: ../drivelogin/LICENSE.
package p115

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/meter"
	"github.com/aliyun/aliyun-oss-go-sdk/oss"
)

const (
	p115MultipartThreshold      int64 = 10 << 20
	p115MultipartTargetPartSize int64 = 8 << 20
	p115MultipartMaxParts             = 10000
	p115MaxMultipartObjectSize  int64 = int64(oss.MaxPartSize) * p115MultipartMaxParts
	ossAgent                          = "aliyun-sdk-android/2.9.1"
)

type p115MultipartChunk struct {
	number int
	offset int64
	size   int64
}

func validateP115UploadSize(size int64) error {
	if size < 0 {
		return fmt.Errorf("p115 upload: invalid size %d", size)
	}
	if size > p115MaxMultipartObjectSize {
		return fmt.Errorf("p115 upload: file size %d exceeds multipart limit %d", size, p115MaxMultipartObjectSize)
	}
	return nil
}

func planP115Multipart(size int64) ([]p115MultipartChunk, error) {
	if size <= 0 {
		return nil, fmt.Errorf("p115 multipart: invalid size %d", size)
	}
	if err := validateP115UploadSize(size); err != nil {
		return nil, err
	}

	partSize := p115MultipartTargetPartSize
	if count := (size + partSize - 1) / partSize; count > p115MultipartMaxParts {
		partSize = (size + p115MultipartMaxParts - 1) / p115MultipartMaxParts
		// Round upward to MiB boundaries so plans are stable and readable.
		const alignment int64 = 1024 * 1024
		partSize = ((partSize + alignment - 1) / alignment) * alignment
	}
	if partSize > int64(oss.MaxPartSize) {
		return nil, fmt.Errorf("p115 multipart: part size %d exceeds OSS limit %d", partSize, oss.MaxPartSize)
	}

	partCount := (size + partSize - 1) / partSize
	if partCount > p115MultipartMaxParts {
		return nil, fmt.Errorf("p115 multipart: part count %d exceeds OSS limit %d", partCount, p115MultipartMaxParts)
	}
	chunks := make([]p115MultipartChunk, 0, int(partCount))
	for offset, number := int64(0), 1; offset < size; offset, number = offset+partSize, number+1 {
		chunkSize := partSize
		if remaining := size - offset; remaining < chunkSize {
			chunkSize = remaining
		}
		chunks = append(chunks, p115MultipartChunk{number: number, offset: offset, size: chunkSize})
	}
	return chunks, nil
}

type ossAccess struct {
	bucket  *oss.Bucket
	expires time.Time
}

func (a *WebArchive) access(ctx context.Context, name string, current *ossAccess, force bool) error {
	if !force && current.bucket != nil && time.Until(current.expires) > 10*time.Minute {
		return nil
	}
	data, _, e := a.control(ctx, ossTokenURL, nil, nil, agent)
	if e != nil {
		return e
	}
	var tok struct {
		AccessKeyID, AccessKeySecret, SecurityToken string
		Expiration                                  time.Time
		StatusCode                                  json.Number
	}
	if json.Unmarshal(data, &tok) != nil || tok.StatusCode != "200" || tok.AccessKeyID == "" || tok.AccessKeySecret == "" || tok.SecurityToken == "" || !tok.Expiration.After(time.Now()) {
		return errWeb
	}
	httpClient := client(a.transport)
	httpClient.Timeout = 0
	c, e := oss.New("https://oss-cn-shenzhen.aliyuncs.com", tok.AccessKeyID, tok.AccessKeySecret, oss.SecurityToken(tok.SecurityToken), oss.HTTPClient(httpClient), oss.EnableCRC(true))
	if e != nil {
		return errWeb
	}
	b, e := c.Bucket(name)
	if e != nil {
		return errWeb
	}
	*current = ossAccess{b, tok.Expiration}
	return nil
}

func (a *WebArchive) uploadOSS(ctx context.Context, f *os.File, size int64, t *ticket, sum, name string) error {
	var cb struct {
		Callback string
		Var      string `json:"callback_var"`
	}
	if !bucketName.MatchString(t.Bucket) || t.Object == "" || json.Unmarshal(t.Callback, &cb) != nil || cb.Callback == "" || cb.Var == "" {
		return errWeb
	}
	var access ossAccess
	if e := a.access(ctx, t.Bucket, &access, false); e != nil {
		return e
	}
	var receipt []byte
	enc := func(s string) string { return base64.StdEncoding.EncodeToString([]byte(s)) }
	options := []oss.Option{oss.UserAgentHeader(ossAgent), oss.WithContext(ctx), oss.Callback(enc(cb.Callback)), oss.CallbackVar(enc(cb.Var)), oss.CallbackResult(&receipt)}
	var e error
	if size <= p115MultipartThreshold {
		bounded, cancel := context.WithTimeout(ctx, 10*time.Minute)
		defer cancel()
		e = access.bucket.PutObject(t.Object, meter.Section(ctx, f, 0, size), append(options, oss.ContentLength(size), oss.WithContext(bounded))...)
	} else {
		e = a.parts(ctx, &access, t, f, size, options)
	}
	if e != nil {
		var se oss.ServiceError
		if errors.As(e, &se) && se.StatusCode > 0 {
			return ResponseError(se.StatusCode)
		}
		var code ResponseError
		if errors.Is(e, ErrReauthorize) || errors.Is(e, ErrWebConflict) || errors.As(e, &code) {
			return e
		}
		return ErrUncertain
	}
	var ack struct {
		State bool
		Data  struct {
			ID     json.Number `json:"file_id"`
			Folder json.Number `json:"cid"`
			Name   string      `json:"file_name"`
			Size   json.Number `json:"file_size"`
			Pick   string      `json:"pick_code"`
			SHA1   string
		}
	}
	if json.Unmarshal(receipt, &ack) != nil || !ack.State {
		return ErrUncertain
	}
	d := ack.Data
	// 115 can replace the provisional pick code at commit. Require a
	// complete callback for that case. Put still checks the final listing.
	rotated := t.Pick != "" && d.Pick != "" && d.Pick != t.Pick
	if rotated && (!decimal.MatchString(d.ID.String()) || d.SHA1 == "" || d.Size == "" || d.Folder == "" || d.Name == "") {
		return ErrWebConflict
	}
	if d.SHA1 != "" && !strings.EqualFold(d.SHA1, sum) || d.Size != "" && d.Size.String() != strconv.FormatInt(size, 10) || d.Folder != "" && d.Folder.String() != a.folder || d.Name != "" && d.Name != name {
		return ErrWebConflict
	}
	if t.FileID != "" && t.FileID != "0" && d.ID != "" && t.FileID != d.ID {
		return ErrWebConflict
	}
	if decimal.MatchString(d.ID.String()) {
		t.FileID = d.ID
	}
	if d.Pick != "" {
		t.Pick = d.Pick
	}
	return nil
}

func (a *WebArchive) parts(ctx context.Context, access *ossAccess, t *ticket, f *os.File, size int64, options []oss.Option) error {
	chunks, e := planP115Multipart(size)
	if e != nil {
		return e
	}
	job, parts, e := beginParts(ctx, access.bucket, t, size, chunks[0].size, oss.Sequential(), oss.EnableSha1(), oss.UserAgentHeader(ossAgent))
	if e != nil {
		return e
	}
	completing := false
	defer func() {
		// Only abort the incomplete upload we initiated. A lost completion
		// response can mean the final file already exists.
		if !completing && sessionStore(ctx) == nil {
			abort, cancel := context.WithTimeout(context.Background(), 30*time.Second)
			defer cancel()
			_ = access.bucket.AbortMultipartUpload(job, oss.WithContext(abort), oss.UserAgentHeader(ossAgent))
		}
	}()
	for _, chunk := range chunks[len(parts):] {
		var part oss.UploadPart
		force := false
		// Once OSS holds completed parts, give transient outages time to
		// recover before aborting the whole upload. Never replay completion.
		attempts := 3
		if len(parts) != 0 {
			attempts = 7
		}
		for attempt := 0; attempt < attempts; attempt++ {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			if attempt > 0 {
				select {
				case <-ctx.Done():
					return ctx.Err()
				case <-time.After(time.Second << (attempt - 1)):
				}
			}
			if e = a.access(ctx, t.Bucket, access, force); e != nil {
				var code ResponseError
				if errors.As(e, &code) && int(code) >= 500 {
					continue
				}
				return e
			}
			partCtx, reader, cancel := meter.Part(ctx, f, chunk.offset, chunk.size)
			part, e = access.bucket.UploadPart(job, reader, chunk.size, chunk.number, oss.UserAgentHeader(ossAgent), oss.WithContext(partCtx))
			cancel()
			if e == nil {
				break
			}
			var se oss.ServiceError
			if errors.As(e, &se) {
				force = se.Code == "SecurityTokenExpired" || se.Code == "InvalidSecurityToken" || se.Code == "InvalidAccessKeyId"
				if force && attempt >= 2 {
					return e
				}
				// Let the archive scheduler apply the shared account cooldown.
				if se.StatusCode == http.StatusTooManyRequests || !force && se.StatusCode < 500 {
					return e
				}
			}
		}
		if e != nil {
			return e
		}
		if part.ETag == "" || part.PartNumber != chunk.number {
			return errWeb
		}
		parts = append(parts, part)
	}
	if e = a.access(ctx, t.Bucket, access, false); e != nil {
		return e
	}
	completing = true
	finish, cancel := context.WithTimeout(ctx, 2*time.Minute)
	defer cancel()
	_, e = access.bucket.CompleteMultipartUpload(job, parts, append(options, oss.WithContext(finish))...)
	return e
}
