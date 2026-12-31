package library

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"time"
)

// Adapted from nianzhibai/91 backend/internal/telegram/commands.go
// (ownsJob and jobControl), 2aeceecb168892596025fbfe17f2dfb5de2bddb0,
// MIT (c) 2026 nianzhibai, ../drivelogin/LICENSE. Only videos bound to
// receipts supplied by this paired Bot are addressable. No arbitrary IDs.
type botReceipt struct{ Key, Video string }
type archiveRequest struct {
	Time          int64
	Receipts      []botReceipt
	Action, Stamp string
}
type archiveItem struct {
	Key    string `json:"key"`
	State  string `json:"state"`
	Action string `json:"action,omitempty"`
	Stamp  string `json:"stamp,omitempty"`
}
type archiveReply struct {
	Items   []archiveItem `json:"items"`
	Changed bool          `json:"changed"`
}

func (l *Library) botArchive(ctx context.Context, nonce string, body []byte) (archiveReply, error) {
	var req archiveRequest
	out := archiveReply{Items: []archiveItem{}}
	if json.Unmarshal(body, &req) != nil || len(req.Receipts) < 1 || len(req.Receipts) > 5 || req.Action != "" && len(req.Receipts) != 1 {
		return out, errBinding
	}
	if !l.panel.accept(nonce, req.Time) {
		return out, errBinding
	}
	for _, receipt := range req.Receipts {
		if !validID.MatchString(receipt.Key) || !validID.MatchString(receipt.Video) {
			return out, errBinding
		}
		var t taskRow
		var mode string
		err := l.db.QueryRowContext(ctx, `SELECT c.id,c.state,coalesce(a.target,''),coalesce(a.release,0),
 coalesce(a.error,''),coalesce(a.attempts,0),coalesce(a.due,0),h.video IS NOT NULL,(SELECT mode FROM policy LIMIT 1)`+taskSource+
			` JOIN handoffs x ON x.video=c.id WHERE x.receipt=? AND c.id=?`, receipt.Key, receipt.Video).
			Scan(&t.ID, &t.State, &t.Target, &t.Release, &t.Error, &t.Attempts, &t.Due, &t.Paused, &mode)
		if errors.Is(err, sql.ErrNoRows) {
			continue
		}
		if err != nil {
			return out, err
		}
		item := archiveItem{Key: receipt.Key, State: t.State}
		l.worker.Lock()
		active := l.active[0] == t.ID || l.active[1] == t.ID
		l.worker.Unlock()
		switch {
		case active:
			item.State = "active"
		case t.State == "remote" || t.State == "kept" || t.State == "local" || t.State == "mounted":
		case t.Paused:
			item.State = "paused"
			item.Action = "resume"
		case t.Error != "":
			item.State = "error"
			if mode != "off" && t.Due > 0 && ((t.Error != "limited" && t.Error != "authorization") || t.Due <= time.Now().Unix()) {
				item.Action = "retry"
			}
		case t.State == "queued" || t.State == "waiting":
			item.Action = "pause"
		}
		if item.Action != "" {
			item.Stamp = fmt.Sprintf("%x", sha256.Sum256([]byte(receipt.Key+"\x00"+t.token())))
		}
		if req.Action != "" {
			if req.Action != item.Action || req.Stamp != item.Stamp {
				return out, nil
			}
			n, e := l.applyTasks(ctx, req.Action, []string{t.token()})
			out.Changed = n == 1
			return out, e
		}
		out.Items = append(out.Items, item)
	}
	return out, nil
}
