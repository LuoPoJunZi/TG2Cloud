package main

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"encoding/pem"
	"math/big"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestHTTPS(t *testing.T) {
	root := t.TempDir()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	raw, err := x509.MarshalECPrivateKey(key)
	if err != nil {
		t.Fatal(err)
	}
	cert := &x509.Certificate{SerialNumber: big.NewInt(1), DNSNames: []string{"media.test"}, NotBefore: time.Now().Add(-time.Minute), NotAfter: time.Now().Add(time.Hour)}
	der, err := x509.CreateCertificate(rand.Reader, cert, cert, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	s := secureSite{domain: "media.test", port: 8443, cert: filepath.Join(root, "cert.pem"), key: filepath.Join(root, "key.pem"), snapshot: "../../../../security/snapshot.json"}
	for path, block := range map[string]*pem.Block{s.cert: {Type: "CERTIFICATE", Bytes: der}, s.key: {Type: "EC PRIVATE KEY", Bytes: raw}} {
		if err = os.WriteFile(path, pem.EncodeToMemory(block), 0600); err != nil {
			t.Fatal(err)
		}
	}
	cfg, err := s.configuration()
	if err != nil || s.authority() != "media.test:8443" {
		t.Fatal(err)
	}
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(204) }))
	server.TLS = cfg
	server.StartTLS()
	defer server.Close()
	leaf, err := x509.ParseCertificate(der)
	if err != nil {
		t.Fatal(err)
	}
	pool := x509.NewCertPool()
	pool.AddCert(leaf)
	for _, name := range []string{"media.test", "wrong.test"} {
		conn, e := tls.DialWithDialer(&net.Dialer{Timeout: 4 * time.Second}, "tcp", server.Listener.Addr().String(), &tls.Config{RootCAs: pool, ServerName: name, MinVersion: tls.VersionTLS12})
		if conn != nil {
			conn.Close()
		}
		if (e == nil) != (name == s.domain) {
			t.Fatal("TLS domain check", e)
		}
	}
	for _, domain := range []string{"", "https://media.test", "127.0.0.1", "wrong.test", "x.test:80"} {
		s.domain = domain
		if _, e := s.configuration(); e == nil {
			t.Fatal("invalid domain accepted", domain)
		}
	}
	h, err := ingress(s.snapshot, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(204) }))
	if err != nil {
		t.Fatal(err)
	}
	for addr, want := range map[string]int{"127.0.0.1:100": 204, "[::ffff:153.61.208.11]:100": 403} {
		r := httptest.NewRequest("GET", "/", nil)
		r.RemoteAddr = addr
		r.Header.Set("X-Forwarded-For", "127.0.0.1")
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		if w.Code != want {
			t.Fatal("address policy", w.Code)
		}
	}
	for _, invalid := range []string{"8.0.0.0/8", "2000::/8", "::ffff:808:808/128", "127.0.0.1/32", "10.0.0.0/24"} {
		tmp := filepath.Join(root, "invalid.json")
		raw := `{"bots":{"deny":["8.8.8.8/32"]},"sail":{"deny":["8.8.4.4/32"]},"addresses":{"deny":["` + invalid + `"]}}`
		if e := os.WriteFile(tmp, []byte(raw), 0600); e != nil {
			t.Fatal(e)
		}
		if _, e := ingress(tmp, h); e == nil {
			t.Fatal("invalid snapshot accepted", invalid)
		}
	}
}
