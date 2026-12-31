// Adapted from nianzhibai/91 backend/internal/drives/p115/{upload,multipart}.go
// at 2aeceecb168892596025fbfe17f2dfb5de2bddb0. Copyright (c) 2026 nianzhibai.
// MIT license: ../drivelogin/LICENSE.
package p115

import (
	"bytes"
	"context"
	"crypto/md5" // Required by the upstream upload protocol.
	"crypto/sha1"
	"encoding/hex"
	"encoding/json"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/SheltonZhu/115driver/pkg/crypto/ec115"
)

const p115UploadMD5Salt = "Qclm8MGWUv59TnrR0XPg"

type p115UploadAuth struct {
	userID    int64
	userKey   string
	sizeLimit int64
}

type p115AppVersionResponse struct {
	Error string `json:"error"`
	Data  struct {
		Win struct {
			Version string `json:"version_code"`
		} `json:"win"`
	} `json:"data"`
}

func generateP115UploadSignature(auth p115UploadAuth, fileID, target string) string {
	first := sha1.Sum([]byte(strconv.FormatInt(auth.userID, 10) + fileID + target + "0"))
	second := sha1.Sum([]byte(auth.userKey + hex.EncodeToString(first[:]) + "000000"))
	return strings.ToUpper(hex.EncodeToString(second[:]))
}

func generateP115UploadToken(userID int64, fileID, preID, timestamp, fileSize, signKey, signValue, appVersion string) string {
	uid := strconv.FormatInt(userID, 10)
	uidMD5 := md5.Sum([]byte(uid))
	payload := p115UploadMD5Salt + fileID + fileSize + signKey + signValue + uid + timestamp + hex.EncodeToString(uidMD5[:]) + appVersion
	token := md5.Sum([]byte(payload))
	return hex.EncodeToString(token[:])
}

var versionNumber = regexp.MustCompile(`^[0-9]+(\.[0-9]+){2,4}$`)

func (a *WebArchive) uploadAuth(ctx context.Context, size int64) (p115UploadAuth, string, error) {
	var auth p115UploadAuth
	var result struct {
		UID     json.Number `json:"user_id"`
		Userkey string
		Limit   json.Number     `json:"size_limit"`
		Allowed json.RawMessage `json:"upload_allowed"`
		State   json.RawMessage
		Errno   json.Number
	}
	b, _, err := a.control(ctx, uploadInfoURL, nil, strings.NewReader(""), agent)
	if err != nil {
		return auth, "", err
	}
	if json.Unmarshal(b, &result) != nil {
		return auth, "", errWeb
	}
	if result.Errno == "99" || result.Errno == "990001" {
		return auth, "", a.authError(ctx)
	}
	if result.UID.String() != a.uid || result.Userkey == "" || string(result.State) == "false" || string(result.State) == "0" {
		return auth, "", errWeb
	}
	switch string(result.Allowed) {
	case "", "true", "1", `"1"`:
	default:
		return auth, "", ResponseError(403)
	}
	auth.userID, err = result.UID.Int64()
	if err != nil {
		return auth, "", errWeb
	}
	auth.userKey = result.Userkey
	if result.Limit != "" {
		auth.sizeLimit, err = result.Limit.Int64()
		if err != nil || auth.sizeLimit < 0 || auth.sizeLimit > 0 && size > auth.sizeLimit {
			return auth, "", errWeb
		}
	}
	version := "35.6.0.3"
	var v p115AppVersionResponse
	if data, _, e := a.control(ctx, appVersionURL, nil, nil, agent); e == nil && json.Unmarshal(data, &v) == nil && versionNumber.MatchString(v.Data.Win.Version) {
		version = v.Data.Win.Version
	}
	return auth, version, nil
}

func (serviceCodec) init(ctx context.Context, a *WebArchive, v url.Values, version string) (data []byte, err error) {
	// The vendor decoder expects a well formed packet. Malformed replies must
	// leave the worker alive and the transfer in reconciliation.
	defer func() {
		if recover() != nil {
			data = nil
			err = ErrUncertain
		}
	}()
	c, e := ec115.NewEcdhCipher()
	if e != nil {
		return nil, errWeb
	}
	ts, e := strconv.ParseInt(v.Get("t"), 10, 64)
	if e != nil {
		return nil, errWeb
	}
	token, e := c.EncodeToken(ts)
	if e != nil {
		return nil, errWeb
	}
	packet, e := c.Encrypt([]byte(v.Encode()))
	if e != nil {
		return nil, errWeb
	}
	resp, _, e := a.control(ctx, uploadInitURL, url.Values{"k_ec": {token}}, bytes.NewReader(packet), "Mozilla/5.0 115Browser/"+version)
	if e != nil {
		return nil, e
	}
	data, e = c.Decrypt(resp)
	if e != nil {
		return nil, ErrUncertain
	}
	return data, nil
}

func (a *WebArchive) initialize(ctx context.Context, auth p115UploadAuth, version, name, sum string, f *os.File, size int64) (ticket, error) {
	pre, e := digest(f, 0, min(128<<10, size))
	if e != nil {
		return ticket{}, e
	}
	target := "U_1_" + a.folder
	v := url.Values{"appid": {"0"}, "appversion": {version}, "userid": {a.uid}, "filename": {name}, "filesize": {strconv.FormatInt(size, 10)}, "fileid": {sum}, "target": {target}, "sig": {generateP115UploadSignature(auth, sum, target)}, "topupload": {"true"}}
	for i := 0; i <= 3; i++ {
		if ctx.Err() != nil {
			return ticket{}, ctx.Err()
		}
		ts := strconv.FormatInt(time.Now().UnixMilli(), 10)
		v.Set("t", ts)
		v.Set("token", generateP115UploadToken(auth.userID, sum, pre, ts, v.Get("filesize"), v.Get("sign_key"), v.Get("sign_val"), version))
		data, e := a.codec.init(ctx, a, v, version)
		if e != nil {
			return ticket{}, e
		}
		var res struct {
			ticket
			StatusCode       json.Number
			PickCode, Target string
		}
		if json.Unmarshal(data, &res) != nil || res.Target != "" && res.Target != target {
			return ticket{}, ErrUncertain
		}
		if res.StatusCode == "99" || res.StatusCode == "990001" {
			return ticket{}, a.authError(ctx)
		}
		if res.StatusCode != "" && res.StatusCode != "0" && !(res.Status == 7 && res.StatusCode == "701") {
			return ticket{}, errWeb
		}
		switch res.Status {
		case 1, 2:
			if res.PickCode != "" {
				res.Pick = res.PickCode
			}
			return res.ticket, nil
		case 7:
			first, last, ok := strings.Cut(res.Check, "-")
			lo, e1 := strconv.ParseInt(first, 10, 64)
			hi, e2 := strconv.ParseInt(last, 10, 64)
			if !ok || e1 != nil || e2 != nil || lo < 0 || hi < lo || hi >= size || res.SignKey == "" || i == 3 {
				return ticket{}, errWeb
			}
			part, e := digest(f, lo, hi-lo+1)
			if e != nil {
				return ticket{}, e
			}
			v.Set("sign_key", res.SignKey)
			v.Set("sign_val", part)
		default:
			return ticket{}, errWeb
		}
	}
	return ticket{}, errWeb
}
