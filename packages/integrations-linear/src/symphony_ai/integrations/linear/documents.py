from __future__ import annotations

WORKSPACE_SNAPSHOT_QUERY = """
query WorkspaceSnapshot {
  teams {
    nodes {
      id
      key
      name
      states {
        nodes {
          id
          name
          type
          color
        }
      }
    }
  }
  projectStatuses {
    nodes {
      id
      name
      type
    }
  }
}
"""

TEAM_LABELS_QUERY = """
query TeamLabels($teamId: String!, $first: Int!, $after: String) {
  team(id: $teamId) {
    id
    key
    labels(first: $first, after: $after) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        id
        name
        color
      }
    }
  }
}
"""

PROJECT_METADATA_QUERY = """
query ProjectMetadata($id: String!) {
  project(id: $id) {
    id
    name
    url
    description
    priority
    content
    status {
      id
      name
      type
    }
    teams {
      nodes {
        id
        key
        name
      }
    }
  }
}
"""

PROJECT_MILESTONES_SNAPSHOT_QUERY = """
query ProjectMilestonesSnapshot($id: String!, $first: Int!, $after: String) {
  project(id: $id) {
    id
    projectMilestones(first: $first, after: $after) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        id
        name
        description
        targetDate
        sortOrder
      }
    }
  }
}
"""

PROJECT_ISSUE_METADATA_SNAPSHOT_QUERY = """
query ProjectIssueMetadataSnapshot($id: String!, $first: Int!, $after: String) {
  project(id: $id) {
    id
    issues(first: $first, after: $after) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        id
        description
      }
    }
  }
}
"""

PROJECT_ISSUE_DETAILS_SNAPSHOT_QUERY = """
query ProjectIssueDetailsSnapshot($id: String!, $first: Int!, $after: String) {
  project(id: $id) {
    id
    issues(first: $first, after: $after) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        id
        title
        priority
        description
        state {
          id
          name
          type
        }
        labels(first: 100) {
          nodes {
            id
            name
          }
        }
        parent {
          id
        }
        projectMilestone {
          id
        }
      }
    }
  }
}
"""

ISSUE_RELATIONS_SNAPSHOT_QUERY = """
query IssueRelationsSnapshot($id: String!, $first: Int!, $after: String) {
  issue(id: $id) {
    id
    relations(first: $first, after: $after) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        id
        type
        relatedIssue {
          id
        }
      }
    }
  }
}
"""

TEAM_PROJECTS_QUERY = """
query TeamProjects($teamId: String!, $first: Int!, $after: String) {
  team(id: $teamId) {
    id
    projects(first: $first, after: $after) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        id
        name
        url
        content
      }
    }
  }
}
"""

PROJECT_CREATE_MUTATION = """
mutation ProjectCreate($input: ProjectCreateInput!) {
  projectCreate(input: $input) {
    success
    project {
      id
      name
      url
      description
      content
      status {
        id
        name
      }
    }
  }
}
"""

PROJECT_UPDATE_MUTATION = """
mutation ProjectUpdate($id: String!, $input: ProjectUpdateInput!) {
  projectUpdate(id: $id, input: $input) {
    success
    project {
      id
      name
      url
      description
      content
      status {
        id
        name
      }
    }
  }
}
"""

PROJECT_MILESTONE_CREATE_MUTATION = """
mutation ProjectMilestoneCreate($input: ProjectMilestoneCreateInput!) {
  projectMilestoneCreate(input: $input) {
    success
    projectMilestone {
      id
      name
      description
      targetDate
      sortOrder
    }
  }
}
"""

PROJECT_MILESTONE_UPDATE_MUTATION = """
mutation ProjectMilestoneUpdate($id: String!, $input: ProjectMilestoneUpdateInput!) {
  projectMilestoneUpdate(id: $id, input: $input) {
    success
    projectMilestone {
      id
      name
      description
      targetDate
      sortOrder
    }
  }
}
"""

ISSUE_CREATE_MUTATION = """
mutation IssueCreate($input: IssueCreateInput!) {
  issueCreate(input: $input) {
    success
    issue {
      id
      title
      identifier
      url
      priority
      description
      state {
        id
        name
      }
      projectMilestone {
        id
      }
      parent {
        id
      }
    }
  }
}
"""

ISSUE_UPDATE_MUTATION = """
mutation IssueUpdate($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) {
    success
    issue {
      id
      title
      identifier
      url
      priority
      description
      state {
        id
        name
      }
      projectMilestone {
        id
      }
      parent {
        id
      }
    }
  }
}
"""

ISSUE_LABEL_CREATE_MUTATION = """
mutation IssueLabelCreate($input: IssueLabelCreateInput!) {
  issueLabelCreate(input: $input) {
    success
    issueLabel {
      id
      name
      color
    }
  }
}
"""

WORKFLOW_STATE_CREATE_MUTATION = """
mutation WorkflowStateCreate($input: WorkflowStateCreateInput!) {
  workflowStateCreate(input: $input) {
    success
    workflowState {
      id
      name
      type
      color
    }
  }
}
"""

ISSUE_RELATION_CREATE_MUTATION = """
mutation IssueRelationCreate($input: IssueRelationCreateInput!) {
  issueRelationCreate(input: $input) {
    success
    issueRelation {
      id
      type
      issue {
        id
      }
      relatedIssue {
        id
      }
    }
  }
}
"""
