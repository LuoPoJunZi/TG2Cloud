package library

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

const resumeSchema = `
CREATE TABLE IF NOT EXISTS upload_sessions(
 video TEXT PRIMARY KEY NOT NULL REFERENCES archives(video) ON DELETE CASCADE,
 sealed BLOB NOT NULL);
CREATE TRIGGER IF NOT EXISTS release_session AFTER UPDATE OF verified ON archives
 WHEN NEW.verified>0 BEGIN DELETE FROM upload_sessions WHERE video=NEW.video; END;
PRAGMA user_version=13;`

// The vault key stays local. A refreshed login can resume only for the same
// account, destination, immutable filename and verified SHA-256.
type resumeStore struct {
	l       *Library
	video   string
	binding []byte
}

func (l *Library) uploadContext(ctx context.Context, j Job, account string) context.Context {
	if account == "" || (j.Kind != "115web" && j.Kind != "115") {
		return ctx
	}
	return p115.WithResume(ctx, l.resumeFor(j, account))
}

func (l *Library) resumeFor(j Job, account string) resumeStore {
	binding, _ := json.Marshal([]any{"multipart-v1", j.Video, j.Size, j.Name, j.Drive, account})
	return resumeStore{l, j.Video, binding}
}

func (s resumeStore) Load(ctx context.Context) ([]byte, error) {
	var sealed []byte
	err := s.l.db.QueryRowContext(ctx, "SELECT sealed FROM upload_sessions WHERE video=?", s.video).Scan(&sealed)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	box, err := s.l.box(false)
	if err != nil {
		return nil, err
	}
	data, err := box.Open(nil, nil, sealed, s.binding)
	if err != nil {
		return nil, errConflict
	}
	return data, nil
}

func (s resumeStore) Save(ctx context.Context, data []byte) error {
	if data == nil {
		_, err := s.l.db.ExecContext(ctx, "DELETE FROM upload_sessions WHERE video=?", s.video)
		return err
	}
	box, err := s.l.box(false)
	if err != nil {
		return err
	}
	_, err = s.l.db.ExecContext(ctx, "INSERT INTO upload_sessions(video,sealed) VALUES(?,?)", s.video, box.Seal(nil, nil, data, s.binding))
	return err
}
