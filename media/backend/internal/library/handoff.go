package library

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"unicode"
)

const handoffSchema = `
CREATE TABLE handoffs(
 receipt TEXT PRIMARY KEY NOT NULL, video TEXT NOT NULL REFERENCES videos(id),
 source TEXT NOT NULL, folder TEXT NOT NULL, filename TEXT NOT NULL
);
CREATE INDEX handoff_video ON handoffs(video);
PRAGMA user_version=3;
`

type handoff struct {
	Key    string `json:"key"`
	ID     string `json:"sha256"`
	Size   int64  `json:"size"`
	File   string `json:"file"`
	Title  string `json:"title"`
	Folder string `json:"folder"`
	Source string `json:"source"`
}

var errRemoteOnly = errors.New("verify archived item")
var errBinding = errors.New("invalid handoff binding")
var taskFile = regexp.MustCompile(`^[1-9][0-9]*-`)

func (h handoff) valid() bool {
	if !taskFile.MatchString(h.File) || taskFile.ReplaceAllString(h.File, "") != h.Title {
		return false
	}
	if !validID.MatchString(h.Key) || !validID.MatchString(h.ID) || h.Size <= 0 {
		return false
	}
	for _, value := range []string{h.File, h.Title, h.Source} {
		if value == "" || len(value) > 1024 || strings.IndexFunc(value, unicode.IsControl) >= 0 {
			return false
		}
	}
	if !filepath.IsLocal(h.File) || filepath.Base(h.File) != h.File || strings.ContainsAny(h.File+h.Title, "/\\:") || h.Title == "." || h.Title == ".." {
		return false
	}
	if len(h.Folder) > 1024 || strings.ContainsAny(h.Folder, "\\:") || strings.IndexFunc(h.Folder, unicode.IsControl) >= 0 {
		return false
	}
	if h.Folder != "" {
		for _, part := range strings.Split(h.Folder, "/") {
			if part == "" || part == "." || part == ".." {
				return false
			}
		}
	}
	return true
}

func (h handoff) save(ctx context.Context, tx *sql.Tx) error {
	_, err := tx.ExecContext(ctx, "INSERT INTO handoffs(receipt,video,source,folder,filename) VALUES(?,?,?,?,?) ON CONFLICT(receipt) DO NOTHING", h.Key, h.ID, h.Source, h.Folder, h.Title)
	if err != nil {
		return err
	}
	var id string
	if err = tx.QueryRowContext(ctx, "SELECT video FROM handoffs WHERE receipt=?", h.Key).Scan(&id); err != nil {
		return err
	}
	if id != h.ID {
		return errBinding
	}
	return nil
}

// Only a complete local file or a verified, independently readable archive
// authorizes the bot to unlink its own name. A row alone is not a receipt.
func (l *Library) confirmed(ctx context.Context, h handoff) error {
	if verifyLocal(ctx, filepath.Join(l.files, h.ID), h.ID, h.Size) == nil {
		return nil
	}
	j, err := l.job(ctx, h.ID)
	if err != nil || j.Verified == 0 || j.Size != h.Size {
		return errBinding
	}
	r, err := l.connect(ctx, j.Drive)
	if err != nil {
		return err
	}
	_, err = r.verify(ctx, j)
	return err
}

func (l *Library) accept(ctx context.Context, inbox string, h handoff) error {
	var bound string
	err := l.db.QueryRowContext(ctx, "SELECT video FROM handoffs WHERE receipt=?", h.Key).Scan(&bound)
	if err == nil {
		if bound != h.ID {
			return errBinding
		}
		return l.confirmed(ctx, h)
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return err
	}
	path := filepath.Join(inbox, h.File)
	if verifyLocal(ctx, path, h.ID, h.Size) != nil {
		return errBinding
	}
	if _, err = l.Get(ctx, h.ID); errors.Is(err, sql.ErrNoRows) {
		if err = l.checkBudget(ctx, h.Size); err != nil {
			return err
		}
	} else if err != nil {
		return err
	}
	// Same filesystem: publishing adds a hard link. The Bot keeps its name
	// until the catalog transaction and the receipt have both committed.
	_, err = l.publish(ctx, path, h.ID, h.Title, h.Size, &h)
	if !errors.Is(err, errRemoteOnly) {
		return err
	}
	if err = l.confirmed(ctx, h); err != nil {
		return err
	}
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if err = h.save(ctx, tx); err != nil {
		return err
	}
	return tx.Commit()
}

// Bind replies to this request. A different local listener cannot simply echo the digest.
func sign(key, direction, nonce, path string, body []byte) string {
	m := hmac.New(sha256.New, []byte(key))
	m.Write([]byte(direction + "\n" + nonce + "\n" + path + "\n"))
	m.Write(body)
	return hex.EncodeToString(m.Sum(nil))
}

// WithBot enables signed private loopback routes only when explicitly paired.
func (l *Library) WithBot(site http.Handler, inbox, key string) (http.Handler, error) {
	if len(key) < 32 || strings.IndexFunc(key, func(r rune) bool { return r < 33 || r > 126 }) >= 0 || !filepath.IsAbs(inbox) {
		return nil, errors.New("invalid Media Bot configuration")
	}
	real, err := filepath.EvalSymlinks(inbox)
	if err != nil || real != filepath.Clean(inbox) {
		return nil, errors.New("expected a private Bot downloads directory")
	}
	info, err := os.Stat(inbox)
	if err != nil || !info.IsDir() {
		return nil, errors.New("missing bot inbox")
	}
	l.panel.Lock()
	l.panel.paired = true
	l.panel.Unlock()
	var process sync.Mutex
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !strings.HasPrefix(r.URL.Path, "/internal/") {
			site.ServeHTTP(w, r)
			return
		}
		w.Header().Set("Cache-Control", "private, no-store")
		nonce := r.Header.Get("X-Media-Nonce")
		limit := int64(16384)
		if r.URL.Path == "/internal/telegram" {
			limit = 384 << 10
		}
		body, readErr := io.ReadAll(http.MaxBytesReader(w, r.Body, limit))
		if readErr != nil || !validID.MatchString(nonce) || blocked.MatchString(r.UserAgent()) ||
			!hmac.Equal([]byte(r.Header.Get("X-Media-Signature")), []byte(sign(key, "request", nonce, r.URL.Path, body))) {
			http.Error(w, "Forbidden", 403)
			return
		}
		respond := func(value any) {
			data, err := json.Marshal(value)
			if err != nil {
				unavailable(w)
				return
			}
			w.Header().Set("Content-Type", "application/json")
			w.Header().Set("X-Media-Signature", sign(key, "response", nonce, r.URL.Path, data))
			_, _ = w.Write(data)
		}
		if r.Method == "POST" && r.URL.Path == "/internal/archive" {
			reply, err := l.botArchive(r.Context(), nonce, body)
			if err == errBinding {
				http.Error(w, "Invalid request", 400)
				return
			}
			if err != nil {
				unavailable(w)
				return
			}
			respond(reply)
			return
		}
		if r.Method == "POST" && r.URL.Path == "/internal/telegram" {
			reply, ok := l.panel.sync(nonce, body)
			if !ok {
				http.Error(w, "Invalid snapshot", 400)
				return
			}
			respond(reply)
			return
		}
		if r.Method == "GET" && r.URL.Path == "/internal/ready" {
			now, e := os.Stat(inbox)
			if e != nil || !os.SameFile(info, now) || l.db.PingContext(r.Context()) != nil {
				unavailable(w)
				return
			}
			respond(map[string]bool{"ready": true})
			return
		}
		if r.Method != "POST" || r.URL.Path != "/internal/ingest" {
			http.NotFound(w, r)
			return
		}
		var h handoff
		dec := json.NewDecoder(bytes.NewReader(body))
		dec.DisallowUnknownFields()
		if dec.Decode(&h) != nil || dec.Decode(new(any)) != io.EOF || !h.valid() {
			http.Error(w, "Invalid handoff", 400)
			return
		}
		if !process.TryLock() {
			http.Error(w, "Busy", 429)
			return
		}
		defer process.Unlock()
		now, e := os.Stat(inbox)
		if e != nil || !os.SameFile(info, now) {
			unavailable(w)
			return
		}
		err := l.accept(r.Context(), inbox, h)
		switch {
		case err == nil:
			respond(map[string]any{"key": h.Key, "sha256": h.ID, "size": h.Size})
		case errors.Is(err, errBudget):
			http.Error(w, "Budget", 507)
		case errors.Is(err, errBinding):
			http.Error(w, "Conflict", 409)
		case errors.Is(err, errVideo):
			http.Error(w, "Invalid video", 422)
		default:
			unavailable(w)
		}
	}), nil
}
