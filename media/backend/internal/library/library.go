// Package library owns the local-only Media catalog. No Telegram or gateway state.
package library

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/meter"
	_ "modernc.org/sqlite"
)

type Library struct {
	processing atomic.Value
	scanWake   chan struct{}
	panel      botPanel
	db         *sql.DB
	files      string
	playing    [64]sync.RWMutex
	worker     sync.Mutex
	active     [2]string
	meters     [2]*meter.Tracker
	wake       chan struct{}
	refresh    [32]sync.Mutex
	transport  http.RoundTripper
}

type Video struct {
	ID         string  `json:"id"`
	Title      string  `json:"title"`
	Size       int64   `json:"bytes"`
	Duration   int64   `json:"duration_ms"`
	Width      int     `json:"width"`
	Height     int     `json:"height"`
	Codec      string  `json:"codec"`
	MIME       string  `json:"mime"`
	Created    int64   `json:"created_at"`
	HasCover   bool    `json:"has_cover"`
	HasPreview bool    `json:"has_preview"`
	HasSheet   bool    `json:"has_storyboard"`
	FPS        float64 `json:"fps,omitempty"`
	BitRate    int64   `json:"bit_rate,omitempty"`
	Audio      string  `json:"audio_codec,omitempty"`
	Channels   int     `json:"channels,omitempty"`
	Hz         int     `json:"sample_rate,omitempty"`
	Category   string  `json:"category,omitempty"`
	State      string  `json:"state,omitempty"`
	Revision   int     `json:"-"`
	Starred    bool    `json:"favorite"`
	Watched    int64   `json:"watched_us,omitempty"`
	Position   int64   `json:"position_ms,omitempty"`
	Finished   bool    `json:"finished,omitempty"`
}

const extras = ",clip IS NOT NULL,sheet IS NOT NULL,coalesce(fps,0),coalesce(bitrate,0),coalesce(audio,''),coalesce(channels,0),coalesce(hz,0)"
const columns = "id,title,bytes,duration_ms,width,height,codec,mime,created_at,cover IS NOT NULL" + extras
const lookupVideo = "SELECT " + columns + " FROM videos LEFT JOIN previews ON previews.video=videos.id WHERE id=?"
const schema = `
CREATE TABLE videos (
 id TEXT PRIMARY KEY NOT NULL CHECK(length(id)=64),
 title TEXT NOT NULL, bytes INTEGER NOT NULL CHECK(bytes>0),
 duration_ms INTEGER NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
 codec TEXT NOT NULL, mime TEXT NOT NULL, created_at INTEGER NOT NULL, cover BLOB
);
CREATE INDEX recent ON videos(created_at DESC,id);
PRAGMA user_version=1;
PRAGMA application_id=1413958979;
`

var validID = regexp.MustCompile("^[a-f0-9]{64}$")

func checkSQLite(name string) error {
	var present, emptyLock bool
	for _, suffix := range []string{"", "-wal", "-shm", "-journal"} {
		info, err := os.Lstat(name + suffix)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil || !info.Mode().IsRegular() {
			return errors.New("invalid SQLite file")
		}
		if suffix == "" {
			present = info.Size() > 0
			// A crashed BEGIN IMMEDIATE can leave a rollback journal on the
			// empty service lock. Let SQLite recover this data-free lock only.
			emptyLock = !present && filepath.Base(name) == "service.lock.db"
		} else if !present && !(emptyLock && suffix == "-journal") {
			return errors.New("missing SQLite database with existing sidecars; restore the complete backup")
		}
	}
	return nil
}

func Open(root string) (*Library, error) {
	if root == "" {
		return nil, errors.New("choose an independent Media data directory")
	}
	base, err := filepath.Abs(filepath.Join(root, "tg2cloud-media-v1"))
	if err != nil {
		return nil, err
	}
	files := filepath.Join(base, "library")
	for _, dir := range []string{base, files} {
		if err = os.MkdirAll(dir, 0700); err != nil {
			return nil, err
		}
		if info, e := os.Lstat(dir); e != nil || !info.IsDir() {
			return nil, errors.New("invalid Media directory")
		}
	}
	name := filepath.Join(base, "media.db")
	if err := checkSQLite(name); err != nil {
		return nil, err
	}
	path := filepath.ToSlash(name)
	if !strings.HasPrefix(path, "/") {
		path = "/" + path
	}
	uri := url.URL{Scheme: "file", Path: path, RawQuery: "_pragma=busy_timeout(5000)&_txlock=immediate"}
	db, err := sql.Open("sqlite", uri.String())
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	if err = initialize(db); err != nil {
		db.Close()
		return nil, err
	}
	return &Library{db: db, files: files, transport: directTransport, wake: make(chan struct{}, 1), scanWake: make(chan struct{}, 1)}, nil
}

func initialize(db *sql.DB) error {
	tx, err := db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var app, version, tables int
	for _, item := range []struct {
		q     string
		value *int
	}{
		{"PRAGMA application_id", &app}, {"PRAGMA user_version", &version}, {"SELECT count(*) FROM sqlite_master", &tables},
	} {
		if err = tx.QueryRow(item.q).Scan(item.value); err != nil {
			return err
		}
	}
	switch {
	case app == 0 && version == 0 && tables == 0:
		if _, err = tx.Exec(schema); err != nil {
			return err
		}
	case app != 1413958979 || version < 1 || version > 13:
		return errors.New("foreign database or unsupported Media schema")
	}
	// Keep onboarding state outside the catalog migration version. This table
	// is compatible with every supported Media database.
	if _, err = tx.Exec(`CREATE TABLE IF NOT EXISTS media_setup(
 key TEXT PRIMARY KEY NOT NULL,
 value TEXT NOT NULL
);`); err != nil {
		return err
	}
	if version < 2 {
		if _, err = tx.Exec(archiveSchema); err != nil {
			return err
		}
	}
	if version < 3 {
		if _, err = tx.Exec(handoffSchema); err != nil {
			return err
		}
	}
	if version < 4 {
		if _, err = tx.Exec(catalogSchema); err != nil {
			return err
		}
	}
	if version < 5 {
		if _, err = tx.Exec(memberSchema); err != nil {
			return err
		}
	}
	if version < 6 {
		if _, err = tx.Exec(vaultSchema); err != nil {
			return err
		}
	}
	if version < 7 {
		if _, err = tx.Exec(`CREATE TABLE IF NOT EXISTS previews(
 video TEXT PRIMARY KEY REFERENCES videos(id) ON DELETE CASCADE,
 fps REAL NOT NULL, bitrate INTEGER NOT NULL, audio TEXT NOT NULL, channels INTEGER NOT NULL,
 hz INTEGER NOT NULL, clip BLOB, sheet BLOB);
 PRAGMA user_version=7;`); err != nil {
			return err
		}
	}
	if version < 8 {
		if _, err = tx.Exec(personalSchema); err != nil {
			return err
		}
	}
	if version < 9 {
		if _, err = tx.Exec(`CREATE TABLE IF NOT EXISTS archive_pauses(video TEXT PRIMARY KEY NOT NULL REFERENCES archives(video) ON DELETE CASCADE);
 PRAGMA user_version=9;`); err != nil {
			return err
		}
	}
	if version < 10 {
		if _, err = tx.Exec(mountSchema + mountedCatalog); err != nil {
			return err
		}
	}
	if version < 11 {
		if _, err = tx.Exec(artSchema); err != nil {
			return err
		}
	}
	if version < 12 {
		if _, err = tx.Exec(controlSchema); err != nil {
			return err
		}
	}
	if version < 13 {
		if _, err = tx.Exec(resumeSchema); err != nil {
			return err
		}
	}
	return tx.Commit()
}
func (l *Library) Close() error { return l.db.Close() }
func readVideo(row interface{ Scan(...any) error }) (v Video, err error) {
	err = row.Scan(&v.ID, &v.Title, &v.Size, &v.Duration, &v.Width, &v.Height, &v.Codec, &v.MIME, &v.Created, &v.HasCover, &v.HasPreview, &v.HasSheet, &v.FPS, &v.BitRate, &v.Audio, &v.Channels, &v.Hz)
	return
}
func (l *Library) Get(ctx context.Context, id string) (Video, error) {
	if !validID.MatchString(id) {
		return Video{}, sql.ErrNoRows
	}
	return readVideo(l.db.QueryRowContext(ctx, lookupVideo+" AND EXISTS(SELECT 1 FROM catalog WHERE id=?1)", id))
}
func (l *Library) List(ctx context.Context, query string, offset int) ([]Video, error) {
	return l.browse(ctx, listing{Query: query}, offset)
}
func (l *Library) browse(ctx context.Context, filter listing, offset int) ([]Video, error) {
	order := map[string]string{"": "created_at DESC,id", "old": "created_at,id", "duration": "duration_ms DESC,id", "size": "bytes DESC,id"}[filter.Sort]
	if filter.Sort == "" {
		switch filter.View {
		case "history", "continue":
			order = "p.watched DESC,id"
		case "favorites":
			order = "p.starred DESC,id"
		}
	}
	rows, err := l.db.QueryContext(ctx, "SELECT "+displayFields+personalFields+catalogFrom+`?4
 WHERE (?1='' OR category=?1) AND (?2='' OR instr(lower(title),lower(?2))>0 OR instr(lower(original),lower(?2))>0 OR instr(lower(category),lower(?2))>0 OR instr(lower(directory),lower(?2))>0 OR instr(lower(mount),lower(?2))>0
 OR EXISTS (SELECT 1 FROM handoffs h WHERE h.video=catalog.id AND instr(lower(h.source||' '||h.folder||' '||h.filename),lower(?2))>0))
 AND (?5='' OR mount=?5) AND `+viewWhere(filter.View)+" ORDER BY "+order+" LIMIT 25 OFFSET ?3", filter.Category, filter.Query, offset, filter.User.Name, filter.Mount)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []Video{}
	for rows.Next() {
		v, e := readDisplay(rows)
		if e != nil {
			return nil, e
		}
		items = append(items, v)
	}
	return items, rows.Err()
}

func regular(path string) (*os.File, os.FileInfo, error) {
	info, err := os.Lstat(path)
	if err != nil {
		return nil, nil, err
	}
	if !info.Mode().IsRegular() || info.Size() == 0 {
		return nil, nil, errors.New("expected a non-empty regular file")
	}
	f, err := os.Open(path)
	if err != nil {
		return nil, nil, err
	}
	opened, err := f.Stat()
	if err != nil || !os.SameFile(info, opened) {
		f.Close()
		return nil, nil, errors.New("file changed")
	}
	return f, opened, nil
}

// Bound dirty pages on slow disks: writeback counts toward the container limit.
const importSyncBytes = 32 << 20

func copyInput(ctx context.Context, dst interface {
	io.Writer
	Sync() error
}, src *os.File, info os.FileInfo) (string, error) {
	hash := sha256.New()
	block := playBuffers.Get().(*[]byte)
	defer playBuffers.Put(block)
	buf := *block
	left := info.Size()
	var pending int64
	for left > 0 {
		if err := ctx.Err(); err != nil {
			return "", err
		}
		n, err := io.ReadFull(src, buf[:min(int64(len(buf)), left)])
		if err != nil {
			return "", err
		}
		if _, err = dst.Write(buf[:n]); err != nil {
			return "", err
		}
		hash.Write(buf[:n])
		left -= int64(n)
		pending += int64(n)
		if pending >= importSyncBytes && left > 0 {
			if err := dst.Sync(); err != nil {
				return "", err
			}
			pending = 0
		}
	}
	after, err := src.Stat()
	if err != nil || after.Size() != info.Size() || !after.ModTime().Equal(info.ModTime()) {
		return "", errors.New("input changed during import")
	}
	return hex.EncodeToString(hash.Sum(nil)), dst.Sync()
}

// Import copies one operator-selected file. The caller always retains the input.
// A committed row is visible only after the complete file has been published.
func (l *Library) Import(ctx context.Context, path string) (Video, error) {
	src, info, err := regular(path)
	if err != nil {
		return Video{}, err
	}
	defer src.Close()
	if err = l.checkBudget(ctx, info.Size()); err != nil {
		return Video{}, err
	}
	tmp, err := os.CreateTemp(l.files, ".incoming-")
	if err != nil {
		return Video{}, err
	}
	defer os.Remove(tmp.Name())
	id, err := copyInput(ctx, tmp, src, info)
	closeErr := tmp.Close()
	if err != nil || closeErr != nil {
		return Video{}, errors.Join(err, closeErr)
	}
	return l.publish(ctx, tmp.Name(), id, filepath.Base(path), info.Size(), nil)
}

var errVideo = errors.New("unsupported Media input")

func (l *Library) publish(ctx context.Context, staged, id, title string, size int64, receipt *handoff) (Video, error) {
	final := filepath.Join(l.files, id)
	existing, err := l.Get(ctx, id)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return Video{}, err
	}
	v := existing
	var cover []byte
	if existing.ID == "" {
		v, err = inspect(ctx, staged)
		if err != nil {
			if receipt != nil && ctx.Err() == nil {
				return Video{}, errVideo
			}
			return Video{}, err
		}
		v.ID = id
		v.Title = title
		v.Size = size
		v.Created = time.Now().Unix()
	}
	if !existing.HasCover {
		cover = poster(ctx, staged, v.Duration)
	}
	needsPreview := !v.HasPreview || !v.HasSheet
	var clip, sheet []byte
	if needsPreview {
		if existing.ID != "" {
			if info, e := inspect(ctx, staged); e == nil {
				v.FPS, v.BitRate, v.Audio, v.Channels, v.Hz = info.FPS, info.BitRate, info.Audio, info.Channels, info.Hz
			}
		}
		clip, sheet = previews(ctx, staged, v)
	}
	if err = ctx.Err(); err != nil {
		return Video{}, err
	}
	// FFprobe and cover generation can take time. Bind the receipt to the
	// file actually published, even if the inbox entry changed meanwhile.
	var stagedInfo os.FileInfo
	if receipt != nil {
		stagedInfo, err = os.Lstat(staged)
		if err != nil || verifyLocal(ctx, staged, id, size) != nil {
			return Video{}, errBinding
		}
	}
	// A duplicate may be several GiB. Hash it before acquiring the sole
	// SQLite writer, then check the file identity again inside the transaction.
	var verified os.FileInfo
	if f, info, e := regular(final); e == nil {
		e = verifyOpen(ctx, f, info, id, v.Size, nil)
		f.Close()
		if e != nil {
			return Video{}, e
		}
		verified = info
	}
	// Serialize publication across CLI processes. A crash after linking leaves a
	// complete content-addressed file that can be adopted on the next import.
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return Video{}, err
	}
	defer tx.Rollback()
	var state string
	err = tx.QueryRowContext(ctx, "SELECT state FROM archives WHERE video=?", id).Scan(&state)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return Video{}, err
	}
	if state == "remote" || state == "cleanup" {
		// Re-importing must not recreate an already released local copy.
		if receipt != nil {
			return Video{}, errRemoteOnly
		}
		if needsPreview {
			if err = savePreview(ctx, tx, v, clip, sheet); err != nil {
				return Video{}, err
			}
			if err = tx.Commit(); err != nil {
				return Video{}, err
			}
			return l.Get(ctx, id)
		}
		return readVideo(tx.QueryRowContext(ctx, lookupVideo, id))
	}
	if existing.ID == "" {
		p, _, _, e := policy(ctx, tx)
		if e != nil {
			return Video{}, e
		}
		if p.Mode == "smart" {
			var used int64
			if e = tx.QueryRow(usageSQL).Scan(&used); e != nil {
				return Video{}, e
			}
			if v.Size > p.Budget-used {
				return Video{}, errBudget
			}
		}
	}
	if err = os.Link(staged, final); err != nil {
		if !os.IsExist(err) {
			return Video{}, fmt.Errorf("publish media: %w", err)
		}
		if verified != nil {
			current, e := os.Lstat(final)
			if e != nil || !os.SameFile(verified, current) || current.Size() != v.Size || !current.ModTime().Equal(verified.ModTime()) {
				return Video{}, errBinding
			}
		} else if err = verifyLocal(ctx, final, id, v.Size); err != nil {
			// A concurrent importer published between the initial check and Link.
			return Video{}, err
		}
	} else if stagedInfo != nil {
		now, e := os.Lstat(final)
		if e != nil || !os.SameFile(stagedInfo, now) || now.Size() != size || !now.ModTime().Equal(stagedInfo.ModTime()) {
			return Video{}, errBinding
		}
	}
	res, err := tx.ExecContext(ctx, `INSERT INTO videos(id,title,bytes,duration_ms,width,height,codec,mime,created_at,cover)
 VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING`, id, v.Title, v.Size, v.Duration, v.Width, v.Height, v.Codec, v.MIME, v.Created, cover)
	if err != nil {
		return Video{}, err
	}
	if n, _ := res.RowsAffected(); n == 1 {
		p, _, _, e := policy(ctx, tx)
		if e != nil {
			return Video{}, e
		}
		if e = schedule(ctx, tx, v, p, false); e != nil {
			return Video{}, e
		}
	} else if cover != nil {
		if _, err = tx.ExecContext(ctx, "UPDATE videos SET cover=? WHERE id=? AND cover IS NULL", cover, id); err != nil {
			return Video{}, err
		}
	}
	if needsPreview {
		if err = savePreview(ctx, tx, v, clip, sheet); err != nil {
			return Video{}, err
		}
	}
	if receipt != nil {
		if err = receipt.save(ctx, tx); err != nil {
			return Video{}, err
		}
	}
	if err = tx.Commit(); err != nil {
		return Video{}, err
	}
	return l.Get(ctx, id)
}

func verifyExisting(path, id string, size int64) error {
	return verifyLocal(context.Background(), path, id, size)
}

func verifyLocal(ctx context.Context, path, id string, size int64) error {
	f, info, err := regular(path)
	if err != nil {
		return err
	}
	defer f.Close()
	return verifyOpen(ctx, f, info, id, size, nil)
}

type archiveReader struct {
	ctx  context.Context
	file *io.SectionReader
}

func (r archiveReader) Read(p []byte) (int, error) {
	if err := r.ctx.Err(); err != nil {
		return 0, err
	}
	return r.file.Read(p)
}

func verifyOpen(ctx context.Context, f *os.File, info os.FileInfo, id string, size int64, additional io.Writer) error {
	h := sha256.New()
	var dst io.Writer = h
	if additional != nil {
		dst = io.MultiWriter(h, additional)
	}
	block := playBuffers.Get().(*[]byte)
	defer playBuffers.Put(block)
	n, err := io.CopyBuffer(dst, archiveReader{ctx, io.NewSectionReader(f, 0, size)}, *block)
	if ctx.Err() != nil {
		return ctx.Err()
	}
	last, statErr := f.Stat()
	if err != nil || statErr != nil || !last.ModTime().Equal(info.ModTime()) || last.Size() != size || n != size || info.Size() != size || hex.EncodeToString(h.Sum(nil)) != id {
		return errors.New("existing media conflict; original retained")
	}
	return nil
}
