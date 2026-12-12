import { useState } from 'react';
import { Button, Card, Flex, Input, Layout, List, Typography, message } from 'antd';

const { Header, Content } = Layout;
const { Title, Text } = Typography;

export default function App() {
  const [items, setItems] = useState(['Learn Ant Design', 'Build something']);
  const [value, setValue] = useState('');
  const [messageApi, contextHolder] = message.useMessage();

  const add = () => {
    const text = value.trim();
    if (!text) return;
    setItems([...items, text]);
    setValue('');
    messageApi.success('Added');
  };

  return (
    <Layout style={{ minHeight: '100vh' }}>
      {contextHolder}
      <Header style={{ display: 'flex', alignItems: 'center' }}>
        <Title level={4} style={{ color: '#fff', margin: 0 }}>
          ThearyHeng
        </Title>
      </Header>
      <Content style={{ padding: 24, maxWidth: 640, width: '100%', margin: '0 auto' }}>
        <Card title="React + Ant Design starter">
          <Text type="secondary">Edit src/App.jsx to start building.</Text>
          <Flex gap="small" style={{ margin: '16px 0' }}>
            <Input
              placeholder="New item"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              onPressEnter={add}
            />
            <Button type="primary" onClick={add}>
              Add
            </Button>
          </Flex>
          <List bordered dataSource={items} renderItem={(item) => <List.Item>{item}</List.Item>} />
        </Card>
      </Content>
    </Layout>
  );
}
