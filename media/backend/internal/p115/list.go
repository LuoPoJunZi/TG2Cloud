package p115

import (
	"context"
	"errors"
)

var errListing = errors.New("incomplete 115 directory")

// Entry deliberately omits playback codes, signed links and account data.
type Entry struct {
	ID, Name  string
	Size      int64
	Directory bool
}

func (a *Archive) List(ctx context.Context, visit func(Entry) error) error {
	_, err := a.d.list(ctx, "", visit)
	return err
}
func (a *WebArchive) List(ctx context.Context, visit func(Entry) error) error {
	_, err := a.list(ctx, "", visit)
	return err
}
