package library

import (
	"bytes"
	"context"
	"encoding/xml"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
)

func escapeSegment(name string) string { return url.PathEscape(name) }

type davResponse struct {
	Href   string `xml:"href"`
	Status string `xml:"status"`
	Stats  []struct {
		Status string `xml:"status"`
		Prop   struct {
			Kind *struct {
				Collection *struct{} `xml:"collection"`
			} `xml:"resourcetype"`
			Size string `xml:"getcontentlength"`
			ETag string `xml:"getetag"`
		} `xml:"prop"`
	} `xml:"propstat"`
}

func davChild(base *url.URL, href string) (string, error) {
	u, err := url.Parse(href)
	if err != nil || href == "" || u.User != nil || u.RawQuery != "" || u.ForceQuery || u.Fragment != "" || u.Opaque != "" || u.Host != "" && (!strings.EqualFold(u.Host, base.Host) || u.Scheme != base.Scheme) || u.Scheme != "" && u.Host == "" {
		return "", errScan
	}
	if strings.Contains(strings.ToLower(u.EscapedPath()), "%2f") || strings.ContainsAny(u.Path, "%\\") {
		return "", errScan
	}
	raw := strings.TrimSuffix(u.Path, "/")
	if raw == strings.TrimSuffix(base.Path, "/") {
		return "", nil
	}
	if strings.HasPrefix(raw, "/") {
		if !strings.HasPrefix(raw, base.Path) {
			return "", errScan
		}
		raw = strings.TrimPrefix(raw, base.Path)
	}
	if !segment(raw) {
		return "", errScan
	}
	return raw, nil
}

func (r remote) listDAV(ctx context.Context, visit func(entry) error) error {
	ctx, cancel := context.WithTimeout(ctx, 45*time.Second)
	defer cancel()
	const props = `<propfind xmlns="DAV:"><prop><resourcetype/><getcontentlength/><getetag/></prop></propfind>`
	req, err := http.NewRequestWithContext(ctx, "PROPFIND", r.base+"/", strings.NewReader(props))
	if err != nil {
		return errScan
	}
	req.SetBasicAuth(r.user, r.secret)
	req.Header.Set("Depth", "1")
	req.Header.Set("Content-Type", "application/xml; charset=utf-8")
	resp, err := r.client.Do(req)
	if err != nil {
		return errScan
	}
	defer resp.Body.Close()
	switch resp.StatusCode {
	case 401, 403:
		return errAuth
	case 429:
		return errLimited
	case 207:
	default:
		return errScan
	}
	const limit = 16 << 20
	b, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil || len(b) > limit {
		return errScan
	}
	dec := xml.NewDecoder(bytes.NewReader(b))
	var result struct {
		XMLName xml.Name      `xml:"multistatus"`
		Items   []davResponse `xml:"response"`
	}
	if dec.Decode(&result) != nil {
		return errScan
	}
	for {
		token, e := dec.Token()
		if e == io.EOF {
			break
		}
		chars, ok := token.(xml.CharData)
		if e != nil || !ok || len(bytes.TrimSpace(chars)) != 0 {
			return errScan
		}
	}
	self := false
	for _, item := range result.Items {
		name, e := davChild(req.URL, item.Href)
		if e != nil || item.Status != "" {
			return errScan
		}
		var dir, known bool
		size := int64(-1)
		var tag string
		for _, s := range item.Stats {
			status := strings.Fields(s.Status)
			if len(status) < 2 || status[1] != "200" {
				continue
			}
			if s.Prop.Kind != nil {
				known = true
				dir = s.Prop.Kind.Collection != nil
			}
			if s.Prop.Size != "" {
				n, parseErr := strconv.ParseInt(strings.TrimSpace(s.Prop.Size), 10, 64)
				if parseErr != nil || n < 0 {
					return errScan
				}
				size = n
			}
			if v := strings.TrimSpace(s.Prop.ETag); len(v) >= 2 && len(v) <= 512 && v[0] == '"' && v[len(v)-1] == '"' && !strings.ContainsAny(v[1:len(v)-1], "\r\n\"") {
				tag = v
			}
		}
		if !known {
			return errScan
		}
		if name == "" {
			if !dir || self {
				return errScan
			}
			self = true
			continue
		}
		if err = visit(entry{name: name, id: name, size: size, dir: dir, etag: tag}); err != nil {
			return err
		}
	}
	if !self {
		return errScan
	}
	return nil
}
