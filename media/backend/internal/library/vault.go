package library

import (
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"crypto/sha256"
	"database/sql"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

// Separate account from immutable targets. Several folders of one 115 user
// share one refresh token, even when older archives still reference them.
const vaultSchema = `
CREATE TABLE IF NOT EXISTS vault(account TEXT PRIMARY KEY, sealed BLOB NOT NULL, expires INTEGER NOT NULL, retry INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS bindings(name TEXT PRIMARY KEY,account TEXT NOT NULL,label TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS unbind AFTER DELETE ON drives BEGIN
 DELETE FROM vault WHERE account='dav:'||OLD.name;
 DELETE FROM bindings WHERE name=OLD.name;
END;
PRAGMA user_version=6;`

type credential struct {
	Access, Refresh string
	Cookie          string `json:",omitempty"`
	account         string
	sealed          []byte
}

func webAccount(id string) bool {
	return strings.HasPrefix(id, "web115:") && cid.MatchString(strings.TrimPrefix(id, "web115:"))
}
func (c credential) valid(id string) bool {
	if webAccount(id) {
		return c.Cookie != "" && c.Access == "" && c.Refresh == ""
	}
	return c.Cookie == "" && c.Access != "" && c.Refresh != ""
}

func (l *Library) box(create bool) (cipher.AEAD, error) {
	path := filepath.Join(filepath.Dir(l.files), "drives.key")
	info, err := os.Lstat(path)
	if os.IsNotExist(err) && create {
		key := make([]byte, 32)
		rand.Read(key)
		f, e := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if e != nil {
			return nil, e
		}
		_, e = f.Write(key)
		if e == nil {
			e = f.Sync()
		}
		closeErr := f.Close()
		if e != nil || closeErr != nil {
			return nil, errAuth
		}
		info, err = os.Lstat(path)
	}
	if err != nil || !info.Mode().IsRegular() || info.Size() != 32 {
		return nil, errAuth
	}
	key, err := os.ReadFile(path)
	if err != nil {
		return nil, errAuth
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, errAuth
	}
	return cipher.NewGCMWithRandomNonce(block)
}
func seal(box cipher.AEAD, id string, c credential) []byte {
	b, _ := json.Marshal(c)
	return box.Seal(nil, nil, b, []byte(id))
}

func (l *Library) bind(ctx context.Context, d Drive, id, label string, c credential, expires int64) error {
	if id == "" || !c.valid(id) {
		return errAuth
	}
	if d.Kind == "webdav" {
		if d.validate() != nil || id != "dav:"+d.Name {
			return errAuth
		}
	} else if d != (Drive{}) || !(webAccount(id) && expires == 0 || strings.HasPrefix(id, "115:") && expires > time.Now().Unix()) {
		return errAuth
	}
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	var count int
	if err = tx.QueryRow("SELECT count(*) FROM vault").Scan(&count); err != nil {
		return err
	}
	box, err := l.box(count == 0)
	if err != nil {
		return err
	}
	if d.Kind == "webdav" {
		var old Drive
		var account string
		err = tx.QueryRow("SELECT d.name,kind,folder,readonly,coalesce(account,'') FROM drives d LEFT JOIN bindings USING(name) WHERE d.name=?", d.Name).Scan(&old.Name, &old.Kind, &old.Folder, &old.ReadOnly, &account)
		switch {
		case errors.Is(err, sql.ErrNoRows):
			if _, err = tx.Exec("INSERT INTO drives VALUES(?,?,?,?)", d.Name, d.Kind, d.Folder, d.ReadOnly); err != nil {
				return err
			}
			if _, err = tx.Exec("INSERT INTO bindings VALUES(?,?,?)", d.Name, id, label); err != nil {
				return err
			}
		case err != nil || old != d || account != id:
			return errAuth
		}
	}
	_, err = tx.Exec(`INSERT INTO vault VALUES(?,?,?,0) ON CONFLICT(account) DO UPDATE SET sealed=excluded.sealed,expires=excluded.expires,retry=0`, id, seal(box, id, c), expires)
	if err != nil {
		return err
	}
	if _, err = tx.Exec("UPDATE archives SET due=0,error='' WHERE error='authorization' AND target IN (SELECT name FROM bindings WHERE account=?)", id); err != nil {
		return err
	}
	return tx.Commit()
}

func (l *Library) credentials(ctx context.Context, name string) (credential, error) {
	var id string
	err := l.db.QueryRowContext(ctx, "SELECT account FROM bindings WHERE name=?", name).Scan(&id)
	if err == sql.ErrNoRows {
		return credential{}, nil
	}
	if err != nil {
		return credential{}, errAuth
	}
	c, e := l.unlock(ctx, id)
	c.account = id
	return c, e
}

func (l *Library) unlock(ctx context.Context, id string) (credential, error) {
	return l.resolve(ctx, id, "")
}
func (l *Library) resolve(ctx context.Context, id, rejected string) (credential, error) {
	if id == "" {
		return credential{}, errAuth
	}
	lock := &l.refresh[sha256.Sum256([]byte(id))[0]%32]
	lock.Lock()
	defer lock.Unlock()
	var b []byte
	var expires, retry int64
	var c credential
	if l.db.QueryRowContext(ctx, "SELECT sealed,expires,retry FROM vault WHERE account=?", id).Scan(&b, &expires, &retry) != nil || retry < 0 {
		return c, errAuth
	}
	box, err := l.box(false)
	if err != nil {
		return c, errAuth
	}
	plain, err := box.Open(nil, nil, b, []byte(id))
	if err != nil || json.Unmarshal(plain, &c) != nil || !c.valid(id) {
		return credential{}, errAuth
	}
	if webAccount(id) {
		c.sealed = b
		return c, nil
	}
	now := time.Now().Unix()
	if rejected != "" && c.Access == rejected {
		if _, err = l.db.ExecContext(ctx, "UPDATE vault SET expires=1 WHERE account=? AND sealed=?", id, b); err != nil {
			return credential{}, errAuth
		}
		expires = 1
	}
	if !strings.HasPrefix(id, "115:") || expires > now+300 {
		return c, nil
	}
	if retry > now {
		if expires > now {
			return c, nil
		}
		return credential{}, errAuth
	}
	// Claim the renewal across independent CLI and server processes. Never hold
	// a SQLite transaction while waiting on the provider.
	res, err := l.db.ExecContext(ctx, "UPDATE vault SET retry=? WHERE account=? AND sealed=? AND retry=?", now+65, id, b, retry)
	if err != nil {
		return credential{}, errAuth
	}
	if n, _ := res.RowsAffected(); n != 1 {
		return credential{}, errAuth
	}
	save, cancel := context.WithTimeout(context.WithoutCancel(ctx), 22*time.Second)
	defer cancel()
	tok, err := p115.Renew(save, l.transport, c.Refresh)
	if err != nil {
		if errors.Is(err, p115.ErrReauthorize) {
			_, _ = l.db.ExecContext(save, "UPDATE vault SET retry=-1 WHERE account=? AND sealed=?", id, b)
		} else if expires > time.Now().Unix() {
			return c, nil
		}
		return credential{}, errAuth
	}
	c = credential{Access: tok.Access, Refresh: tok.Refresh}
	res, err = l.db.ExecContext(save, "UPDATE vault SET sealed=?,expires=?,retry=? WHERE account=? AND sealed=?", seal(box, id, c), now+tok.Seconds, now+65, id, b)
	if err != nil {
		return credential{}, errAuth
	}
	if n, _ := res.RowsAffected(); n != 1 {
		return credential{}, errAuth
	}
	return c, nil
}
func (l *Library) renewDue(ctx context.Context) {
	now := time.Now().Unix()
	rows, err := l.db.QueryContext(ctx, "SELECT account FROM vault WHERE expires>0 AND expires<=? AND retry BETWEEN 0 AND ?", now+300, now)
	if err != nil {
		return
	}
	var ids []string
	for rows.Next() {
		var id string
		if rows.Scan(&id) == nil && strings.HasPrefix(id, "115:") {
			ids = append(ids, id)
		}
	}
	rows.Close()
	for _, id := range ids {
		if ctx.Err() != nil {
			return
		}
		_, _ = l.unlock(ctx, id)
	}
}
func (l *Library) renewLoop(ctx context.Context) {
	tick := time.NewTicker(time.Minute)
	defer tick.Stop()
	for {
		l.renewDue(ctx)
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		}
	}
}
