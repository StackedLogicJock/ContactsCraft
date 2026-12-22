import React, { useState } from 'react';
import Layout from './components/layout';
import { ContactsList } from './components/contacts-list';
import { SyncStatus } from './components/sync-status';
import { Card } from './components/ui/card';

function App() {
  const [activeTab, setActiveTab] = useState<'contacts' | 'groups' | 'sync'>('contacts');

  return (
    <Layout>
      <div className="space-y-6">
        <div className="flex justify-between items-end">
          <div>
            <h2 className="text-3xl font-bold text-gray-900">Dashboard</h2>
            <p className="text-gray-500">Welcome back to ContactsCraft.</p>
          </div>
          <SyncStatus />
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <Card title="Total Contacts" value="0" icon="users" />
          <Card title="Groups" value="0" icon="folder" />
          <Card title="Sync Status" value="Ready" icon="refresh-cw" />
        </div>

        <div className="bg-white rounded-xl shadow-sm border border-gray-200 overflow-hidden">
          <div className="p-4 border-b border-gray-200 flex gap-4">
            <button 
              onClick={() => setActiveTab('contacts')}
              className={`px-4 py-2 rounded-md text-sm font-medium transition-colors ${activeTab === 'contacts' ? 'bg-blue-50 text-blue-700' : 'text-gray-600 hover:bg-gray-50'}`}
            >
              Contacts
            </button>
            <button 
              onClick={() => setActiveTab('groups')}
              className={`px-4 py-2 rounded-md text-sm font-medium transition-colors ${activeTab === 'groups' ? 'bg-blue-50 text-blue-700' : 'text-gray-600 hover:bg-gray-50'}`}
            >
              Groups
            </button>
            <button 
              onClick={() => setActiveTab('sync')}
              className={`px-4 py-2 rounded-md text-sm font-medium transition-colors ${activeTab === 'sync' ? 'bg-blue-50 text-blue-700' : 'text-gray-600 hover:bg-gray-50'}`}
            >
              Sync Settings
            </button>
          </div>
          <div className="p-4">
            {activeTab === 'contacts' && <ContactsList />}
            {activeTab === 'groups' && <div className="p-8 text-center text-gray-500">Groups feature coming soon.</div>}
            {activeTab === 'sync' && <div className="p-8 text-center text-gray-500">Sync settings coming soon.</div>}
          </div>
        </div>
      </div>
    </Layout>
  );
}

export default App;
