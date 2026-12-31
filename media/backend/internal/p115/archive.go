package p115

import (
	"context"
	"errors"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"
)

// Archive uses the same authenticated upload implementation as the probe.
// A missing callback is reconciled by name and a full independent readback.
type Archive struct{ d drive }

var ErrAbsent = errors.New("115 file missing")

func (a *Archive) Check(ctx context.Context) error {
	_, err := a.d.lookup(ctx, "")
	return err
}

func NewArchive(folder, token string, transport http.RoundTripper) (*Archive, error) {
	if !decimal.MatchString(folder) || token == "" {
		return nil, errors.New("missing 115 authorization or folder")
	}
	c := client(transport)
	c.Timeout = 0 // the caller sets a deadline, including the streamed body
	return &Archive{drive{token, folder, c}}, nil
}

func (a *Archive) Put(ctx context.Context, name string, f *os.File, size int64, sum string) (string, error) {
	if len(sum) != 40 {
		return "", errors.New("missing upload digest")
	}
	existing, err := a.d.lookup(ctx, name)
	if err != nil {
		return "", err
	}
	if existing.ID != "" {
		return "", errors.New("115 name already present")
	}
	t, err := a.d.upload(ctx, f, name, sum, size)
	if err != nil {
		return "", err
	}
	e, err := a.d.lookup(ctx, name)
	if err != nil {
		return "", err
	}
	if e.ID == "" || e.Size.String() != strconv.FormatInt(size, 10) || !strings.EqualFold(e.SHA1, sum) ||
		(t.FileID != "" && t.FileID != "0" && e.ID != t.FileID) || (t.Pick != "" && e.Pick != t.Pick) {
		return "", errors.New("115 receipt needs review")
	}
	return e.ID.String(), nil
}

func (a *Archive) Resolve(ctx context.Context, name, id string, size int64, ua string) (string, string, error) {
	ctx, cancel := context.WithTimeout(ctx, 45*time.Second)
	defer cancel()
	e, err := a.d.lookup(ctx, name)
	if err != nil {
		return "", "", err
	}
	if e.ID == "" {
		return "", "", ErrAbsent
	}
	if id != "" && id != e.ID.String() || e.Size.String() != strconv.FormatInt(size, 10) {
		return "", "", errors.New("115 object unavailable or changed")
	}
	link, err := a.d.link(ctx, e, ua)
	return link, e.ID.String(), err
}
