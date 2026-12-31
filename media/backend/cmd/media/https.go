package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/library"
)

type secureSite struct {
	domain, cert, key, snapshot string
	proxy                       bool
	port                        int
}

var domainRE = regexp.MustCompile(`^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$`)

func (s secureSite) authority() string {
	if s.port == 443 {
		return s.domain
	}
	return fmt.Sprintf("%s:%d", s.domain, s.port)
}

func (s secureSite) configuration() (*tls.Config, error) {
	if len(s.domain) > 253 || !domainRE.MatchString(s.domain) || s.port < 1 || s.port > 65535 {
		return nil, errors.New("invalid HTTPS domain or port")
	}
	pair, err := tls.LoadX509KeyPair(s.cert, s.key)
	if err != nil {
		return nil, errors.New("cannot load HTTPS certificate and private key")
	}
	leaf, err := x509.ParseCertificate(pair.Certificate[0])
	now := time.Now()
	if err != nil || leaf.VerifyHostname(s.domain) != nil || now.Before(leaf.NotBefore) || !now.Before(leaf.NotAfter) {
		return nil, errors.New("certificate expired, not yet valid or wrong domain")
	}
	return &tls.Config{MinVersion: tls.VersionTLS12, GetCertificate: func(hello *tls.ClientHelloInfo) (*tls.Certificate, error) {
		if !strings.EqualFold(hello.ServerName, s.domain) {
			return nil, errors.New("incorrect server name")
		}
		return &pair, nil
	}}, nil
}

func ingress(path string, site http.Handler) (http.Handler, error) {
	var sources map[string]struct {
		Deny    []string `json:"deny"`
		Expires int64    `json:"expires"`
	}
	data, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(data, &sources) != nil {
		return nil, errors.New("invalid access policy snapshot")
	}
	var prefixes []netip.Prefix
	for _, source := range []string{"addresses", "bots", "sail"} {
		if len(sources[source].Deny) == 0 {
			return nil, errors.New("missing source prefixes")
		}
		for _, text := range sources[source].Deny {
			p, e := netip.ParsePrefix(text)
			if e != nil || p.Addr().Is4In6() || p.Bits() < 20 || (p.Addr().Is6() && p.Bits() < 40) || !p.Addr().IsGlobalUnicast() || p.Addr().IsPrivate() || p != p.Masked() {
				return nil, errors.New("invalid source prefix")
			}
			prefixes = append(prefixes, p)
		}
	}
	if sources["sail"].Expires <= time.Now().Unix() {
		fmt.Fprintln(os.Stderr, "Media: SAIL snapshot expired, retaining previous policy")
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		peer, e := netip.ParseAddrPort(r.RemoteAddr)
		if e != nil {
			http.Error(w, "Invalid peer", 400)
			return
		}
		for _, p := range prefixes {
			if p.Contains(peer.Addr().Unmap()) {
				w.Header().Set("Cache-Control", "no-store")
				http.Error(w, "Forbidden", 403)
				return
			}
		}
		site.ServeHTTP(w, r)
	}), nil
}

func (s secureSite) listen(l *library.Library, password string) (net.Listener, http.Handler, error) {
	cfg, err := s.configuration()
	if err != nil {
		return nil, nil, err
	}
	site, err := l.PublicHandler(s.authority(), password)
	if err != nil {
		return nil, nil, err
	}
	site, err = ingress(s.snapshot, site)
	if err != nil {
		return nil, nil, err
	}
	ln, err := net.Listen("tcp", fmt.Sprintf(":%d", s.port))
	if err != nil {
		return nil, nil, err
	}
	return tls.NewListener(ln, cfg), site, nil
}

func runServers(ctx context.Context, local, public net.Listener, handler, site http.Handler) error {
	if public == nil {
		return serve(ctx, local, handler)
	}
	child, cancel := context.WithCancel(ctx)
	defer cancel()
	done := make(chan error, 2)
	go func() { done <- serve(child, local, handler) }()
	go func() { done <- serve(child, public, site) }()
	first := <-done
	cancel()
	return errors.Join(first, <-done)
}
