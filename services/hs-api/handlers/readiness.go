package handlers

import (
	"context"
	"encoding/json"
	"net/http"
	"time"

	"go.laravel.com/web"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/battlegrounds"
	"github.com/manacost-labs/hs-data-api/services/hs-api/internal/buildinfo"
)

// ReadinessProbe verifies that the bg-matches route family on this Go instance can serve
// verified data from its own storage path (Section 8 admission checklist).
type ReadinessProbe struct {
	BackendName string
	Store       battlegrounds.GroupsStore
	IsEnabled   func() bool
	Timeout     time.Duration
}

type readinessReport struct {
	OK         bool           `json:"ok"`
	Build      buildinfo.Info `json:"build"`
	Backend    string         `json:"backend"`
	Enabled    bool           `json:"enabled"`
	Revision   string         `json:"revision,omitempty"`
	GroupCount int            `json:"group_count"`
	Error      string         `json:"error,omitempty"`
}

// Check handles GET /internal/ready/bg-matches.
func (p *ReadinessProbe) Check(r *web.Request) *web.Response {
	timeout := p.Timeout
	if timeout <= 0 {
		timeout = 2 * time.Second
	}
	ctx, cancel := context.WithTimeout(r, timeout)
	defer cancel()

	report := readinessReport{
		Build:   buildinfo.Current(),
		Backend: p.BackendName,
		Enabled: p.IsEnabled == nil || p.IsEnabled(),
	}

	if !report.Enabled {
		report.OK = false
		report.Error = "match library is operationally disabled"
		return readinessJSON(http.StatusServiceUnavailable, report)
	}
	if p.Store == nil {
		report.OK = false
		report.Error = "store not configured"
		return readinessJSON(http.StatusServiceUnavailable, report)
	}

	res, err := p.Store.QueryGroups(ctx, battlegrounds.GroupsFilter{})
	if err != nil {
		report.OK = false
		report.Error = err.Error()
		return readinessJSON(http.StatusServiceUnavailable, report)
	}

	report.OK = true
	report.Revision = res.Revision
	report.GroupCount = len(res.Groups)
	return readinessJSON(http.StatusOK, report)
}

func readinessJSON(status int, report readinessReport) *web.Response {
	body, _ := json.Marshal(report)
	return &web.Response{
		Status: status,
		Header: http.Header{
			"Content-Type":  []string{"application/json"},
			"Cache-Control": []string{"no-store"},
			"X-HS-Build-ID": []string{buildinfo.BuildID},
		},
		Body: body,
	}
}
