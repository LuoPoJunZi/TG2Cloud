package library

import (
	"context"
	"errors"
	"net"
	"net/http"
	"net/netip"
	"strings"
	"syscall"
	"time"
)

// Matched against the repository policy in TestPolicyDestinations.
var deniedNets = []netip.Prefix{
	netip.MustParsePrefix("153.61.224.0/22"),
	netip.MustParsePrefix("160.79.104.0/23"),
	netip.MustParsePrefix("2607:6bc0::/48"),
}
var deniedDomains = []string{"anthropic.com", "claude.ai", "claude.com"}

func deniedHost(host string) bool {
	host = strings.TrimRight(strings.ToLower(strings.NewReplacer("。", ".", "．", ".", "｡", ".").Replace(host)), ".")
	for _, domain := range deniedDomains {
		if host == domain || strings.HasSuffix(host, "."+domain) {
			return true
		}
	}
	if ip, err := netip.ParseAddr(host); err == nil {
		for _, p := range deniedNets {
			if p.Contains(ip.Unmap()) {
				return true
			}
		}
	}
	return false
}

// Check the IP selected by the dialer, not an earlier DNS lookup. Only this
// process's archive client is affected. Local WebDAV targets remain supported.
var directTransport = archiveTransport(false)
var webTransport = archiveTransport(true)

func archiveTransport(public bool) *http.Transport {
	dialer := &net.Dialer{Timeout: 20 * time.Second, KeepAlive: 30 * time.Second,
		ControlContext: func(_ context.Context, _, addr string, _ syscall.RawConn) error {
			host, _, err := net.SplitHostPort(addr)
			if public {
				ip, e := netip.ParseAddr(host)
				ip = ip.Unmap()
				if e != nil || !ip.IsGlobalUnicast() || ip.IsPrivate() || netip.MustParsePrefix("100.64.0.0/10").Contains(ip) {
					return errors.New("public WebDAV required")
				}
			}
			if err != nil || deniedHost(host) {
				return errors.New("destination not allowed")
			}
			return nil
		}}
	return &http.Transport{DialContext: dialer.DialContext, TLSHandshakeTimeout: 15 * time.Second,
		ResponseHeaderTimeout: 60 * time.Second, IdleConnTimeout: 90 * time.Second, MaxResponseHeaderBytes: 1 << 20,
		ExpectContinueTimeout: time.Second}
}
