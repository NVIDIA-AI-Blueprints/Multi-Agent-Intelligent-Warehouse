/**
 * After an approved action — from this tab or another client (the notebook,
 * curl, another browser tab) — the UI shows it:
 *  1. WORLD → LIVE → CHANGES lists the entities the runtime changed, from
 *     GET /world/live, above the scenario overlay.
 *  2. The status bar's PENDING and EXECUTIONS come from GET /demo/status in
 *     Demo Mode, not from this tab's session history.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import WorldChanges from '../components/world/WorldChanges';
import StatusBar from '../components/StatusBar';
import { worldAPI, WorldChangesResponse, WorldLiveResponse } from '../services/worldAPI';
import { useDemoStatus } from '../hooks/useDemoStatus';

jest.mock('../services/worldAPI', () => ({
  worldAPI: { getChanges: jest.fn(), getLive: jest.fn() },
}));
jest.mock('../hooks/useDemoStatus', () => ({ useDemoStatus: jest.fn() }));
jest.mock('../hooks/useRuntimeStatus', () => ({
  useRuntimeStatus: () => ({ data: undefined }),
}));
jest.mock('../services/api', () => ({
  healthAPI: { getLive: () => Promise.resolve({ status: 'alive' }) },
}));

const mockedWorld = worldAPI as jest.Mocked<typeof worldAPI>;
const mockedDemoStatus = useDemoStatus as jest.Mock;

function wrap(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const changes: WorldChangesResponse = {
  warehouse_id: 'DC-47',
  dataset_id: 'dc47-demo-v1',
  scenario_id: 'labor_shortage',
  scenario_name: 'Labor shortage',
  scenario_active: true,
  scenario_severity: 'HIGH',
  base_checksum: 'abc123',
  world_clock_seconds: 120,
  overlay_event_count: 0,
  affected_entity_count: 0,
  events: [],
  affected_entities: [],
};

const live: WorldLiveResponse = {
  warehouse_id: 'DC-47',
  dataset_id: 'dc47-demo-v1',
  base_checksum: 'abc123',
  scenario_id: 'labor_shortage',
  scenario_active: true,
  runtime_status: 'ACTIVE',
  world_clock: null,
  summary: {
    workers: 10,
    idle_workers: 2,
    equipment: 5,
    available_equipment: 5,
    tasks: 120,
    pending_tasks: 118,
    in_progress_tasks: 2,
  },
  changed_entities: [
    {
      entity_id: 'worker-000005',
      entity_type: 'worker',
      label: 'Worker 5',
      changed_fields: [{ field: 'current_task_id', before_value: null, after_value: 'task-000012' }],
      note: 'changed from scenario initial state',
    },
    {
      entity_id: 'task-000012',
      entity_type: 'task',
      label: 'Task 12',
      changed_fields: [{ field: 'assigned_worker_id', before_value: null, after_value: 'worker-000005' }],
      note: 'changed from scenario initial state',
    },
  ],
  last_execution: {
    execution_id: 'exec-1234abcd',
    trace_id: 'trace-5678efgh',
    outcome: 'executed',
    pre_kpi: null,
    post_kpi: null,
    kpi_delta: null,
  },
};

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  mockedWorld.getChanges.mockResolvedValue(changes);
  mockedWorld.getLive.mockResolvedValue(live);
});

describe('WORLD → LIVE → CHANGES', () => {
  it('lists the entities the runtime changed and the last execution', async () => {
    wrap(<WorldChanges worldView="live" />);
    expect(await screen.findByTestId('live-runtime-changes')).toBeInTheDocument();
    expect(screen.getByText('Runtime changes since scenario start (2)')).toBeInTheDocument();
    expect(screen.getAllByTestId('changed-entity-card')).toHaveLength(2);
    expect(screen.getAllByText('worker-000005').length).toBeGreaterThan(0);
    expect(screen.getByTestId('live-last-execution')).toHaveTextContent('Last execution: executed · exec-123');
  });

  it('still shows the scenario overlay below', async () => {
    wrap(<WorldChanges worldView="live" />);
    await screen.findByTestId('live-runtime-changes');
    expect(screen.getAllByText(/Labor shortage/).length).toBeGreaterThan(0);
  });

  it('the SCENARIO view does not query /world/live', async () => {
    wrap(<WorldChanges worldView="scenario" />);
    expect(await screen.findAllByText(/Labor shortage/)).not.toHaveLength(0);
    expect(screen.queryByTestId('live-runtime-changes')).not.toBeInTheDocument();
    expect(mockedWorld.getLive).not.toHaveBeenCalled();
  });
});

describe('status bar counts', () => {
  function segValue(label: string) {
    return screen.getByText(label).nextElementSibling;
  }

  it('uses the server counts in Demo Mode', () => {
    mockedDemoStatus.mockReturnValue({
      status: { pending_approvals: [{}, {}], executions: { executed: 3, failed: 1 } },
    });
    wrap(<StatusBar />);
    expect(segValue('PENDING')).toHaveTextContent('2');
    expect(segValue('EXECUTIONS')).toHaveTextContent('3');
  });

  it('shows 0 executions when the server reports none', () => {
    mockedDemoStatus.mockReturnValue({ status: { pending_approvals: [] } });
    wrap(<StatusBar />);
    expect(segValue('EXECUTIONS')).toHaveTextContent('0');
  });

  it('falls back to this tab\'s history outside Demo Mode', () => {
    mockedDemoStatus.mockReturnValue({ status: null });
    sessionStorage.setItem(
      'maiw_decision_history',
      JSON.stringify([
        { result: { decision: { status: 'requires_human_approval' } } },
        { result: { success: true } },
      ]),
    );
    wrap(<StatusBar />);
    expect(segValue('PENDING')).toHaveTextContent('1');
    expect(segValue('EXECUTIONS')).toHaveTextContent('1');
  });
});
